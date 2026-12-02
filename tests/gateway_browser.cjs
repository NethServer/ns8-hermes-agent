// Run from test_gateway.py against its disposable issuer and real dashboard.
const [moduleName, host, frontPort, issuer, issuerPort, spki] = process.argv.slice(2);
const { chromium } = require(moduleName);
const assert = require("node:assert/strict");

(async () => {
    const browser = await chromium.launch({
        executablePath: process.env.CHROME_BIN || "/usr/bin/google-chrome",
        args: [
            "--no-proxy-server",
            `--ignore-certificate-errors-spki-list=${spki}`,
            `--host-resolver-rules=MAP ${host}:443 127.0.0.1:${frontPort},MAP ${issuer} 127.0.0.1`,
        ],
    });
    try {
        const page = await browser.newPage();
        await page.goto(`https://${host}/`);
        await page.getByText("Sign in as Dana").click();
        await page.getByRole("button", { name: "Log out" }).waitFor();
        assert.equal(new URL(page.url()).pathname.replace(/\/$/, ""), "/hermes-4");
        await page.goto(`https://${host}/config`);
        await page.getByRole("button", { name: "Log out" }).waitFor();
        await page.reload();
        await page.getByRole("button", { name: "Log out" }).click();
        await page.getByRole("heading", { name: "Signed out of Hermes" }).waitFor();
        assert.equal(new URL(page.url()).pathname, "/signed-out");
        await page.getByRole("link", { name: "Sign in" }).click();
        await page.getByText("Sign in as Dana").waitFor();
        assert.equal(new URL(page.url()).host, `${issuer}:${issuerPort}`);
    } finally {
        await browser.close();
    }
})().catch((error) => { console.error(error.message); process.exitCode = 1; });
