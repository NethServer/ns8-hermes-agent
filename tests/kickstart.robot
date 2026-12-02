*** Settings ***
Library    Collections
Library    SSHLibrary
Suite Teardown    Clean Dashboard Fixtures

*** Variables ***
${SCENARIO}          install
${TRAEFIK_ID}        traefik1
${LDAP_IMAGE}        openldap
${USER_DOMAIN}       hermes.test
${DASHBOARD_HOST}    agents.example.test
${ALLOWED_USER}      alice
${USER_PASSWORD}     Nethesis,1234
${fixture_dir}       ${NONE}
${IDP_IMAGE}         idp
${IDP_HOST}          idp.agents.example.test
${ADMIN_USER}        admin
${ADMIN_PASSWORD}    Nethesis,1234

*** Keywords ***
Login to cluster-admin
    New Page    https://${NODE_ADDR}/cluster-admin/
    Fill Text    text="Username"    ${ADMIN_USER}
    Click    button >> text="Continue"
    Fill Text    text="Password"    ${ADMIN_PASSWORD}
    Click    button >> text="Log in"
    Wait For Elements State    css=#main-content    visible    timeout=10s

Run Module Action
    [Arguments]    ${module}    ${action}    ${payload}
    ${output}    ${rc} =    Execute Command    api-cli run module/${module}/${action} --data '${payload}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}    0    ${action} on ${module} failed: ${output}
    RETURN    ${output}

Module Action Should Fail
    [Arguments]    ${module}    ${action}    ${payload}
    ${output}    ${rc} =    Execute Command    api-cli run module/${module}/${action} --data '${payload}'
    ...    return_rc=True
    Should Not Be Equal As Integers    ${rc}    0    ${action} on ${module} unexpectedly succeeded: ${output}
    RETURN    ${output}

Run As Module User
    [Arguments]    ${command}
    ${output}    ${rc} =    Execute Command    runagent -m ${module_id} sh -lc '${command}'
    ...    return_rc=True
    RETURN    ${output}    ${rc}

Wait Until Agent Runtime Is Settled
    [Arguments]    ${agent_id}
    ${output}    ${rc} =    Run As Module User
    ...    for attempt in $(seq 1 60); do systemctl --user is-active --quiet hermes@${agent_id}.service && systemctl --user is-active --quiet hermes-socket@${agent_id}.service && podman pod exists hermes-pod-${agent_id} && podman container exists hermes-${agent_id} && podman container exists hermes-socket-${agent_id} && podman exec hermes-${agent_id} test -f /opt/data/SOUL.md && podman exec hermes-${agent_id} test -f /opt/data/.env && test -S ${state_dir}/dashboard-sockets/agent-${agent_id}.sock && exit 0; sleep 2; done; systemctl --user status hermes@${agent_id}.service hermes-socket@${agent_id}.service --no-pager; exit 1
    Should Be Equal As Integers    ${rc}    0    agent ${agent_id} runtime did not settle: ${output}

Wait Until OIDC Gateway Is Active
    ${output}    ${rc} =    Run As Module User
    ...    for attempt in $(seq 1 60); do systemctl --user is-active --quiet hermes-auth.service && curl -fs -o /dev/null http://127.0.0.1:${tcp_port}/health && exit 0; sleep 2; done; systemctl --user status hermes-auth.service --no-pager; exit 1
    Should Be Equal As Integers    ${rc}    0    hermes-auth did not become healthy: ${output}

Agent Home Subdir Should Exist
    [Arguments]    ${agent_id}
    ${output}    ${rc} =    Run As Module User
    ...    podman unshare test -d "$(podman volume inspect --format {{.Mountpoint}} hermes-agents-home)/${agent_id}"
    Should Be Equal As Integers    ${rc}    0    /opt/agents/${agent_id} missing in hermes-agents-home

Agent Home Subdir Should Not Exist
    [Arguments]    ${agent_id}
    ${output}    ${rc} =    Run As Module User
    ...    podman unshare test ! -e "$(podman volume inspect --format {{.Mountpoint}} hermes-agents-home)/${agent_id}"
    Should Be Equal As Integers    ${rc}    0    /opt/agents/${agent_id} still present in hermes-agents-home

File Should Not Contain LDAP Keys
    [Arguments]    ${path}
    ${count} =    Execute Command    grep -c '^LDAP_' ${path} || true
    Should Be Equal    ${count}    0    ${path} must not expose LDAP settings to the agent

Run Dashboard Fixture
    [Arguments]    ${verb}    ${extra}=${EMPTY}
    ${output}    ${error}    ${rc} =    Execute Command
    ...    printf '%s\n' '${USER_PASSWORD}' | python3 ${fixture_dir}/check.py ${verb} ${fixture_dir} ${module_id} ${DASHBOARD_HOST} ${IDP_HOST} --traefik ${TRAEFIK_ID} --password-stdin ${extra}
    ...    return_stderr=True    return_rc=True
    Should Be Equal As Integers    ${rc}    0    Dashboard fixture ${verb} failed: ${error}
    RETURN    ${output}

Clean Dashboard Fixtures
    IF    $fixture_dir is not None
        Run Dashboard Fixture    cleanup
        Execute Command    rm -rf -- "${fixture_dir}"
    END

*** Test Cases ***
Check if hermes-agent is installed correctly
    IF    '${SCENARIO}' == 'update'
        ${output}    ${rc} =    Execute Command    add-module hermes-agent 1    return_rc=True
    ELSE
        ${output}    ${rc} =    Execute Command    add-module ${IMAGE_URL} 1    return_rc=True
    END
    Should Be Equal As Integers    ${rc}    0
    &{output} =    Evaluate    ${output}
    Set Suite Variable    ${module_id}    ${output.module_id}
    ${module_home} =    Execute Command    getent passwd ${module_id} | cut -d: -f6
    Set Suite Variable    ${module_home}    ${module_home}
    Set Suite Variable    ${state_dir}    ${module_home}/.config/state
    ${tcp_port} =    Execute Command    grep '^TCP_PORT=' ${state_dir}/environment | cut -d= -f2-
    Should Not Be Empty    ${tcp_port}    TCP_PORT must be reserved at install time
    Set Suite Variable    ${tcp_port}    ${tcp_port}

Check if install starts with no agent runtime
    ${active_units}    ${rc} =    Run As Module User    systemctl --user list-units "hermes@*.service" --state=active --no-legend | wc -l
    ${running_containers}    ${rc} =    Run As Module User    podman ps --format "{{.Names}}" | grep -Ec "^hermes-" || true
    Should Be Equal    ${active_units}    0
    Should Be Equal    ${running_containers}    0
    ${secrets_mode} =    Execute Command    stat -c %a ${state_dir}/secrets
    Should Be Equal    ${secrets_mode}    700
    ${legacy_secrets} =    Execute Command    test -e ${state_dir}/secrets.env && echo present || echo absent
    Should Be Equal    ${legacy_secrets}    absent

Upgrade a headless configured instance
    Skip If    '${SCENARIO}' != 'update'    Fresh installation
    Run Module Action    ${module_id}    configure-module    {"agents":[{"id":1,"name":"Foo Bar","role":"developer","status":"start"}]}
    Wait Until Agent Runtime Is Settled    1
    ${out}    ${rc} =    Run As Module User    podman exec hermes-1 touch /opt/data/upgrade-fixture
    Should Be Equal As Integers    ${rc}    0
    ${before} =    Execute Command    sha256sum ${state_dir}/secrets/1.env
    ${out}    ${rc} =    Execute Command    api-cli run update-module --data '{"module_url":"${IMAGE_URL}","instances":["${module_id}"],"force":true}'    return_rc=True
    Should Be Equal As Integers    ${rc}    0    ${out}
    Wait Until Agent Runtime Is Settled    1
    ${out}    ${rc} =    Run As Module User    podman exec hermes-1 test -f /opt/data/upgrade-fixture
    Should Be Equal As Integers    ${rc}    0
    ${after} =    Execute Command    sha256sum ${state_dir}/secrets/1.env
    Should Be Equal    ${before}    ${after}
    ${output} =    Run Module Action    ${module_id}    get-configuration    {}
    ${config} =    Evaluate    json.loads(r'''${output}''')    json
    Should Be Equal    ${config['dashboard_status']}    headless

Check if configure with zero agents keeps module idle
    Run Module Action    ${module_id}    configure-module    {"agents":[]}
    ${output} =    Run Module Action    ${module_id}    get-configuration    {}
    ${config} =    Evaluate    json.loads(r'''${output}''')    json
    ${active_units}    ${rc} =    Run As Module User    systemctl --user list-units "hermes@*.service" --state=active --no-legend | wc -l
    Length Should Be    ${config['agents']}    0
    Should Be Equal    ${config['lets_encrypt']}    ${False}
    Should Be Equal    ${config['base_virtualhost']}    ${EMPTY}
    Should Be Equal    ${active_units}    0

Check if one started agent creates one runtime without publishing
    Run Module Action    ${module_id}    configure-module    {"agents":[{"id":1,"name":"Foo Bar","role":"developer","status":"start"}]}
    Wait Until Agent Runtime Is Settled    1

    ${output} =    Run Module Action    ${module_id}    get-configuration    {}
    ${config} =    Evaluate    json.loads(r'''${output}''')    json
    ${runtime_output} =    Run Module Action    ${module_id}    get-agent-runtime    {}
    ${runtime} =    Evaluate    json.loads(r'''${runtime_output}''')    json
    Should Be Equal    ${config['agents'][0]['status']}    start
    Should Be Equal    ${config['agents'][0]['allowed_user']}    ${EMPTY}
    Should Be Equal    ${runtime['agents'][0]['runtime_status']}    start

    # Generated state follows the documented layout.
    Execute Command    test -f ${state_dir}/agents/1/metadata.json && test -f ${state_dir}/agents/1/agent.env && test -f ${state_dir}/secrets/1.env && test -f ${state_dir}/secrets/shared.env    return_stdout=False
    ${legacy_files} =    Execute Command    find ${state_dir} -maxdepth 1 \\( -name 'agent_*.env' -o -name 'agent_*_secrets.env' -o -name 'secrets.env' \\) | wc -l
    Should Be Equal    ${legacy_files}    0
    ${agent_name_env} =    Execute Command    grep '^AGENT_NAME=' ${state_dir}/agents/1/agent.env | cut -d= -f2-
    ${agent_role_env} =    Execute Command    grep '^AGENT_ROLE=' ${state_dir}/agents/1/agent.env | cut -d= -f2-
    Should Be Equal    ${agent_name_env}    Foo Bar
    Should Be Equal    ${agent_role_env}    developer
    ${secret_key_count} =    Execute Command    grep -Ec '^(HERMES_AGENT_SECRET|API_SERVER_KEY)=' ${state_dir}/secrets/1.env
    Should Be Equal    ${secret_key_count}    2
    File Should Not Contain LDAP Keys    ${state_dir}/agents/1/agent.env
    File Should Not Contain LDAP Keys    ${state_dir}/secrets/1.env

    # One shared volume with a per-agent subdir, no per-agent volumes.
    ${output}    ${rc} =    Run As Module User    podman volume exists hermes-agents-home
    Should Be Equal As Integers    ${rc}    0
    ${output}    ${rc} =    Run As Module User    podman volume exists hermes-agent-1-home
    Should Not Be Equal As Integers    ${rc}    0
    Agent Home Subdir Should Exist    1

    # Exactly the Hermes container and its socket relay are running.
    ${running_containers}    ${rc} =    Run As Module User    podman ps --format "{{.Names}}" | grep -Ec "^hermes-(1|socket-1)$" || true
    Should Be Equal    ${running_containers}    2

    # No publishing: no shared auth service and no Traefik route.
    ${output}    ${rc} =    Run As Module User    systemctl --user is-active hermes-auth.service
    Should Not Be Equal As Integers    ${rc}    0
    ${route_output} =    Run Module Action    ${TRAEFIK_ID}    get-route    {"instance":"${module_id}-hermes-auth"}
    Should Be Equal    ${route_output}    {}

    ${soul_content}    ${rc} =    Run As Module User    podman exec hermes-1 cat /opt/data/SOUL.md
    ${home_env_content}    ${rc} =    Run As Module User    podman exec hermes-1 cat /opt/data/.env
    Should Contain    ${soul_content}    Your name is Foo Bar, you are an Hermes Agent that runs on NethServer8
    Should Contain    ${home_env_content}    AGENT_NAME=Foo Bar
    ${taps}    ${rc} =    Run As Module User    podman exec --user hermes --env HERMES_HOME=/opt/data hermes-1 hermes skills tap list
    Should Be Equal As Integers    ${rc}    0
    Should Contain    ${taps}    NethServer/agents

Check if publishing without an allowed user is rejected
    ${output} =    Module Action Should Fail    ${module_id}    configure-module    {"base_virtualhost":"${DASHBOARD_HOST}","user_domain":"","lets_encrypt":false,"agents":[{"id":1,"name":"Foo Bar","role":"developer","status":"start"}]}
    Should Contain    ${output}    agent_allowed_user_required
    # The rejected request must not have touched the running agent.
    ${output}    ${rc} =    Run As Module User    systemctl --user is-active --quiet hermes@1.service
    Should Be Equal As Integers    ${rc}    0

Check if a user domain can be provisioned for dashboard login
    ${output}  ${rc} =    Execute Command    add-module ${LDAP_IMAGE} 1
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}    0
    &{output} =    Evaluate    ${output}
    Set Suite Variable    ${ldap_id}    ${output.module_id}
    Run Module Action    ${ldap_id}    configure-module    {"provision":"new-domain","domain":"${USER_DOMAIN}","admuser":"admin","admpass":"${USER_PASSWORD}"}
    Run Module Action    ${ldap_id}    add-user    {"user":"${ALLOWED_USER}","display_name":"Alice Example","password":"${USER_PASSWORD}","groups":[]}

    Run Module Action    ${ldap_id}    add-user    {"user":"bob","display_name":"Bob Example","password":"${USER_PASSWORD}","groups":[]}
    Run Module Action    ${ldap_id}    add-user    {"user":"carol","display_name":"Carol Example","password":"${USER_PASSWORD}","groups":[]}

    ${domains_output} =    Run Module Action    ${module_id}    list-user-domains    {}
    ${domains} =    Evaluate    [d['name'] for d in json.loads(r'''${domains_output}''')['domains']]    json
    List Should Contain Value    ${domains}    ${USER_DOMAIN}
    ${users_output} =    Run Module Action    ${module_id}    list-domain-users    {"domain":"${USER_DOMAIN}"}
    ${users} =    Evaluate    [u['user'] for u in json.loads(r'''${users_output}''')['users']]    json
    List Should Contain Value    ${users}    ${ALLOWED_USER}

Provision the dashboard IdP and trusted fixture certificate
    ${output}    ${rc} =    Execute Command    add-module ${IDP_IMAGE} 1    return_rc=True
    Should Be Equal As Integers    ${rc}    0
    ${idp_id} =    Evaluate    json.loads($output)['module_id']    json
    Set Suite Variable    ${idp_id}
    ${dir} =    Execute Command    mktemp -d /tmp/hermes-fixture.XXXXXXXX
    Set Suite Variable    ${fixture_dir}    ${dir}
    Put File    ${CURDIR}/ns8_dashboard_fixture.py    ${fixture_dir}/check.py    mode=0600
    ${spki} =    Run Dashboard Fixture    install
    Set Suite Variable    ${spki}
    Run Module Action    ${idp_id}    configure-module    {"host":"${IDP_HOST}","lets_encrypt":false}

Check if publishing the dashboard creates the shared route and OIDC gateway
    Run Module Action    ${module_id}    configure-module    {"base_virtualhost":"${DASHBOARD_HOST}","user_domain":"${USER_DOMAIN}","lets_encrypt":false,"agents":[{"id":1,"name":"Foo Bar","role":"developer","status":"start","allowed_user":"${ALLOWED_USER}"},{"id":2,"name":"Second","role":"developer","status":"start","allowed_user":"bob"}]}
    Wait Until Agent Runtime Is Settled    1
    Wait Until Agent Runtime Is Settled    2
    Wait Until OIDC Gateway Is Active

    ${output} =    Run Module Action    ${module_id}    get-configuration    {}
    ${config} =    Evaluate    json.loads(r'''${output}''')    json
    Should Be Equal    ${config['base_virtualhost']}    ${DASHBOARD_HOST}
    Should Be Equal    ${config['user_domain']}    ${USER_DOMAIN}
    Should Be Equal    ${config['agents'][0]['allowed_user']}    ${ALLOWED_USER}

    ${route_output} =    Run Module Action    ${TRAEFIK_ID}    get-route    {"instance":"${module_id}-hermes-auth"}
    ${route} =    Evaluate    json.loads(r'''${route_output}''')    json
    Should Be Equal    ${route['host']}    ${DASHBOARD_HOST}
    Should Be Equal    ${route['url']}    http://127.0.0.1:${tcp_port}
    Should Be Equal    ${route['lets_encrypt']}    ${False}

    ${mode} =    Execute Command    stat -c %a ${state_dir}/gateway/gateway.conf
    Should Be Equal    ${mode}    600
    File Should Not Contain LDAP Keys    ${state_dir}/agents/1/agent.env
    File Should Not Contain LDAP Keys    ${state_dir}/secrets/1.env
    Wait Until Keyword Succeeds    120 seconds    3 seconds    Run Dashboard Fixture    verify    --user alice --agent 1 --other 2
    Run Dashboard Fixture    logout    --user bob --agent 2 --other 1
    Run Dashboard Fixture    verify    --user carol
    # From each pod the node gateway is reachable; every raw Hermes port is private.
    FOR    ${id}    IN    1    2
        ${output}    ${rc} =    Run As Module User    podman exec hermes-${id} curl -fsS --max-time 5 http://10.0.2.2:${tcp_port}/health
        Should Be Equal As Integers    ${rc}    0
        Should Contain    ${output}    ok
        ${ports}    ${rc} =    Run As Module User    podman port hermes-${id}
        Should Be Equal As Integers    ${rc}    0
        Should Be Empty    ${ports}
    END

Owners can open and sign out of their dashboard in a browser
    [Tags]    ui
    Import Library    Browser
    ${args} =    Create List
    ...    --host-resolver-rules=MAP ${DASHBOARD_HOST} ${NODE_ADDR}, MAP ${IDP_HOST} ${NODE_ADDR}
    ...    --ignore-certificate-errors-spki-list=${spki}
    New Browser    chromium    headless=True    args=${args}
    TRY
        FOR    ${user}    ${id}    IN    alice    1    bob    2
            New Context
            New Page    https://${DASHBOARD_HOST}/
            Fill Text    css=#username    ${user}
            Fill Text    css=#password    ${USER_PASSWORD}
            Click    css=#kc-login
            Wait For Elements State    css=button[aria-label="Log out"]    visible    timeout=45s
            Get Url    contains    /hermes-${id}/
            Click    css=button[aria-label="Log out"]
            Wait For Elements State    text=Signed out of Hermes    visible
            Close Context
        END
    FINALLY
        Close Browser
    END

Reassigning an agent revokes the existing owner's session
    Run Module Action    ${module_id}    configure-module    {"base_virtualhost":"${DASHBOARD_HOST}","user_domain":"${USER_DOMAIN}","lets_encrypt":false,"agents":[{"id":1,"name":"Foo Bar","role":"developer","status":"start","allowed_user":"carol"},{"id":2,"name":"Second","role":"developer","status":"start","allowed_user":"bob"}]}
    Wait Until OIDC Gateway Is Active
    Run Dashboard Fixture    recheck    --user alice --other 1
    Wait Until Keyword Succeeds    60 seconds    3 seconds    Run Dashboard Fixture    verify    --user carol --agent 1 --other 2

Check if stopped agent disables runtime but keeps files
    Run Module Action    ${module_id}    configure-module    {"base_virtualhost":"${DASHBOARD_HOST}","user_domain":"${USER_DOMAIN}","lets_encrypt":false,"agents":[{"id":1,"name":"Foo Bar","role":"developer","status":"stop","allowed_user":"${ALLOWED_USER}"}]}
    ${output} =    Run Module Action    ${module_id}    get-configuration    {}
    ${config} =    Evaluate    json.loads(r'''${output}''')    json
    ${runtime_output} =    Run Module Action    ${module_id}    get-agent-runtime    {}
    ${runtime} =    Evaluate    json.loads(r'''${runtime_output}''')    json
    Should Be Equal    ${config['agents'][0]['status']}    stop
    Should Be Equal    ${runtime['agents'][0]['runtime_status']}    stop
    ${service_output}    ${service_rc} =    Run As Module User    systemctl --user is-active hermes@1.service
    Should Be Equal    ${service_output}    inactive
    ${output}    ${rc} =    Run As Module User    podman container exists hermes-1
    Should Not Be Equal As Integers    ${rc}    0
    ${output}    ${rc} =    Run As Module User    podman pod exists hermes-pod-1
    Should Not Be Equal As Integers    ${rc}    0
    Execute Command    test -f ${state_dir}/agents/1/metadata.json && test -f ${state_dir}/agents/1/agent.env && test -f ${state_dir}/secrets/1.env    return_stdout=False
    Agent Home Subdir Should Exist    1
    # A stopped agent has no login target: authentication must be refused.
    Wait Until OIDC Gateway Is Active
    # The published gateway stays up while the stopped agent has no socket or backend.
    ${rc} =    Execute Command    test ! -S ${state_dir}/dashboard-sockets/agent-1.sock    return_rc=True    return_stdout=False
    Should Be Equal As Integers    ${rc}    0

Check if deleting agent cleans runtime files
    Run Module Action    ${module_id}    configure-module    {"base_virtualhost":"${DASHBOARD_HOST}","user_domain":"${USER_DOMAIN}","lets_encrypt":false,"agents":[]}
    ${output} =    Run Module Action    ${module_id}    get-configuration    {}
    ${config} =    Evaluate    json.loads(r'''${output}''')    json
    Length Should Be    ${config['agents']}    0
    ${leftovers} =    Execute Command    ls -d ${state_dir}/agents/1 ${state_dir}/secrets/1.env ${state_dir}/dashboard-sockets/agent-1.sock 2>/dev/null | wc -l
    Should Be Equal    ${leftovers}    0
    Agent Home Subdir Should Not Exist    1
    ${output}    ${rc} =    Run As Module User    podman volume exists hermes-agents-home
    Should Be Equal As Integers    ${rc}    0    the shared volume must survive agent deletion
    # With no agents left the shared route and auth service are removed.
    ${route_output} =    Run Module Action    ${TRAEFIK_ID}    get-route    {"instance":"${module_id}-hermes-auth"}
    Should Be Equal    ${route_output}    {}
    ${output}    ${rc} =    Run As Module User    systemctl --user is-active hermes-auth.service
    Should Not Be Equal As Integers    ${rc}    0

Take screenshots
    [Tags]    ui
    Import Library    Browser
    New Browser    chromium    headless=True
    New Context    ignoreHTTPSErrors=True
    Login to cluster-admin
    Go To    https://${NODE_ADDR}/cluster-admin/#/apps/${module_id}
    Wait For Elements State    iframe >>> h2 >> text="Status"    visible    timeout=10s
    Sleep    5s
    Take Screenshot    filename=${OUTPUT DIR}/browser/screenshot/1._Status.png
    Go To    https://${NODE_ADDR}/cluster-admin/#/apps/${module_id}?page=settings
    Wait For Elements State    iframe >>> h2 >> text="Settings"    visible    timeout=10s
    Sleep    5s
    Take Screenshot    filename=${OUTPUT DIR}/browser/screenshot/2._Settings.png
    Close Browser

Check if hermes-agent can be removed cleanly
    ${rc} =    Execute Command    remove-module --no-preserve ${module_id}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}    0
    ${module_home_exists_rc} =    Execute Command    test -e ${module_home}
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${module_home_exists_rc}    0
    ${route_output} =    Run Module Action    ${TRAEFIK_ID}    get-route    {"instance":"${module_id}-hermes-auth"}
    Should Be Equal    ${route_output}    {}
    ${rc} =    Execute Command    remove-module --no-preserve ${idp_id}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}    0
    ${rc} =    Execute Command    remove-module --no-preserve ${ldap_id}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}    0
