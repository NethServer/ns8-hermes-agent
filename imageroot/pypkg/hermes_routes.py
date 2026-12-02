"""Look up the node's published hostname owners through Traefik's routeadm API."""

import sys


def hostname_routes(traefik, hostname):
    """Return matching route instance names, or None if ownership is unknown."""
    import agent.tasks

    if not traefik or not hostname:
        return None

    try:
        result = agent.tasks.run(agent_id=traefik, action="list-routes", data={"expand_list": True})
        routes = result["output"]
        if result["exit_code"] or not isinstance(routes, list):
            raise ValueError
        owners = set()
        for route in routes:
            instance, host = route["instance"], route.get("host")
            if not isinstance(instance, str) or not instance:
                raise ValueError
            # A path-only router legitimately has no host. A missing or
            # incomplete row cannot establish that the hostname is free.
            if host is None and isinstance(route.get("path"), str) and route["path"].startswith("/"):
                continue
            if not isinstance(host, str) or not host:
                raise ValueError
            if host.lower().rstrip(".") == hostname.lower().rstrip("."):
                owners.add(instance)
        return owners
    except Exception:
        print("Cannot establish hostname ownership from the Traefik route inventory", file=sys.stderr)
        return None
