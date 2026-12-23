import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createControlServer } from "../control.mjs";

const servers = [];
const htmlPath = fileURLToPath(new URL("../control.html", import.meta.url));

afterEach(async () => {
  await Promise.all(
    servers.splice(0).map(
      (server) => new Promise((resolve) => server.close(resolve)),
    ),
  );
});

function viaIngress(url, init = {}) {
  return fetch(url, {
    ...init,
    headers: { "X-Ingress-Path": "/api/hassio_ingress/test", ...init.headers },
  });
}

async function fixture(fetchImpl, fromSupervisor = true) {
  const { server } = createControlServer({
    apiUrl: "http://waha.test:3000",
    apiKey: "test-secret-key-123",
    sessionName: "default",
    htmlPath,
    supervisorAddress: fromSupervisor ? "127.0.0.1" : undefined,
    fetchImpl,
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  servers.push(server);
  const address = server.address();
  return `http://127.0.0.1:${address.port}`;
}

test("blocks control access outside Home Assistant ingress", async () => {
  const base = await fixture(async () => new Response("{}"), false);
  const response = await viaIngress(`${base}/control/overview`);
  assert.equal(response.status, 403);
});

test("serves the ingress root when Supervisor sends a double slash", async () => {
  const base = await fixture(async () => new Response("{}"));
  const response = await viaIngress(`${base}//`);
  assert.equal(response.status, 200);
  const html = await response.text();
  const csp = response.headers.get("content-security-policy");
  const nonce = csp.match(/script-src 'nonce-([^']+)'/)[1];
  assert.ok(csp.includes(`style-src 'nonce-${nonce}'`));
  assert.ok(!csp.includes("unsafe-inline"));
  assert.ok(html.includes(`<script nonce="${nonce}">`));
  assert.ok(html.includes(`<style nonce="${nonce}">`));
  const next = await viaIngress(`${base}/`);
  assert.ok(!next.headers.get("content-security-policy").includes(nonce));
});

test("overview calls WAHA with the configured API key", async () => {
  const requests = [];
  const base = await fixture(async (url, init) => {
    requests.push({ url: String(url), key: init.headers.get("X-Api-Key") });
    if (String(url).includes("/api/sessions")) {
      return Response.json([{ name: "default", status: "WORKING", config: { webhooks: [{ hmac: { key: "private" } }] } }]);
    }
    assert.equal(String(url), "http://waha.test:3000/api/version");
    return Response.json({ version: "2026.11.1", engine: "GOWS" });
  });
  const response = await viaIngress(`${base}/control/overview`);
  const body = await response.json();
  assert.equal(response.status, 200);
  assert.equal(body.version.version, "2026.11.1");
  assert.equal(body.version.engine, "GOWS");
  assert.equal(body.configuredSession, "default");
  assert.ok(!JSON.stringify(body).includes("test-secret-key-123"));
  assert.deepEqual(body.sessions, [{ name: "default", status: "WORKING" }]);
  assert.equal(requests.length, 2);
  assert.ok(requests.every((request) => request.key === "test-secret-key-123"));
});

test("session creation and QR requests retain the configured session and authenticated API paths", async () => {
  const requests = [];
  const base = await fixture(async (url, init) => {
    requests.push({ url: String(url), init });
    if (url.pathname.endsWith("/auth/qr")) {
      return Response.json({ mimetype: "image/png", data: "cXI=", config: { secret: "private" } });
    }
    return Response.json({ status: "ok", config: { secret: "private" } });
  });
  const created = await viaIngress(`${base}/control/session`, { method: "POST" });
  assert.equal(created.status, 201);
  assert.deepEqual(await created.json(), { status: "ok" });
  assert.equal(requests[0].url, "http://waha.test:3000/api/sessions");
  assert.equal(requests[0].init.method, "POST");
  assert.deepEqual(JSON.parse(requests[0].init.body), { name: "default", start: true });
  assert.equal(requests[0].init.headers.get("Content-Type"), "application/json");
  const qr = await viaIngress(`${base}/control/session/default/qr`);
  assert.equal(qr.status, 200);
  assert.deepEqual(await qr.json(), { mimetype: "image/png", data: "cXI=" });
  assert.equal(requests[1].url, "http://waha.test:3000/api/default/auth/qr");
  assert.ok(requests.every(({ init }) => init.headers.get("X-Api-Key") === "test-secret-key-123"));
  const invalid = await viaIngress(`${base}/control/session/bad%20name/qr`);
  assert.equal(invalid.status, 400);
  const malformed = await viaIngress(`${base}/control/session/%/restart`, { method: "POST" });
  assert.equal(malformed.status, 400);
  assert.ok(requests.every(({ init }) => init.redirect === "error"));
  assert.equal(requests.length, 2);
});

test("loopback health checks return no version or credentials", async () => {
  const base = await fixture(async (url, init) => {
    assert.equal(String(url), "http://waha.test:3000/api/version");
    assert.equal(init.headers.get("X-Api-Key"), "test-secret-key-123");
    return Response.json({ version: "2026.9.1", engine: "GOWS" });
  }, false);
  const response = await fetch(`${base}/health`);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { status: "ok" });
});

test("Supervisor ingress headers stay out of upstream requests", async () => {
  const base = await fixture(async (_url, init) => {
    assert.equal(init.headers.get("X-Remote-User-Id"), null);
    assert.equal(init.headers.get("X-Ingress-Path"), null);
    assert.equal(init.headers.get("X-Forwarded-Prefix"), null);
    return Response.json([]);
  });
  assert.equal((await fetch(`${base}/control/overview`)).status, 403);
  const response = await fetch(`${base}/control/overview`, { headers: { "X-Forwarded-Prefix": "/api/hassio_ingress/test" } });
  assert.equal(response.status, 200);
  assert.ok(!(await response.text()).includes("test-secret-key-123"));
});

test("session actions are restricted and forwarded", async () => {
  let calledUrl;
  const base = await fixture(async (url) => {
    calledUrl = String(url);
    return Response.json({ status: "ok", config: { secret: "private" } });
  });
  const response = await viaIngress(`${base}/control/session/default/restart`, { method: "POST" });
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { status: "ok" });
  assert.equal(calledUrl, "http://waha.test:3000/api/sessions/default/restart");
  const invalid = await viaIngress(`${base}/control/session/default/logout`, { method: "POST" });
  assert.equal(invalid.status, 404);
});

test("known API credentials are redacted from upstream failures on every control path", async () => {
  const base = await fixture(async () => Response.json(
    { message: "Upstream rejected test-secret-key-123" },
    { status: 401 },
  ));
  for (const [path, method, status] of [
    ["/health", "GET", 503],
    ["/control/overview", "GET", 502],
    ["/control/session", "POST", 502],
    ["/control/session/default/restart", "POST", 502],
    ["/control/session/default/qr", "GET", 502],
  ]) {
    const response = await viaIngress(`${base}${path}`, { method });
    assert.equal(response.status, status);
    const text = await response.text();
    assert.ok(!text.includes("test-secret-key-123"), path);
    assert.ok(!text.includes("Upstream rejected"), path);
  }
});
