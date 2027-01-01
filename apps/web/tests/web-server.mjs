import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import http from "node:http";
import net from "node:net";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const SERVER = fileURLToPath(new URL("../server.js", import.meta.url));

async function freePort() {
  const probe = net.createServer().listen(0, "127.0.0.1");
  await once(probe, "listening");
  const { port } = probe.address();
  probe.close();
  await once(probe, "close");
  return port;
}

/** A real web server before a synthetic runtime and core API; `onCall` may answer a call in its own way. */
export async function startWeb(t, { env = {}, onCall } = {}) {
  const calls = [];
  const runtime = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    calls.push(req.url);
    if (onCall?.(req, res, Buffer.concat(chunks))) return;
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ status: "ok", answer: { segments: [{ text: "synthetic" }] } }));
  });
  runtime.listen(0, "127.0.0.1");
  await once(runtime, "listening");
  t.after(() => {
    runtime.closeAllConnections();
    runtime.close();
  });
  const port = await freePort();
  const cleanEnv = Object.fromEntries(
    Object.entries(process.env).filter(([name]) => !/^(SSRA_|SPACE_)/.test(name)),
  );
  const child = spawn(process.execPath, [SERVER], {
    env: {
      ...cleanEnv,
      HOSTNAME: "127.0.0.1",
      PORT: String(port),
      INTERNAL_RUNTIME_URL: `http://127.0.0.1:${runtime.address().port}`,
      INTERNAL_API_URL: `http://127.0.0.1:${runtime.address().port}`,
      ...env,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  t.after(() => child.kill("SIGKILL"));
  const log = [];
  child.stderr.on("data", (chunk) => log.push(String(chunk)));
  const printed = [];
  child.stdout.on("data", (chunk) => printed.push(String(chunk)));
  await once(child.stdout, "data");
  return { base: `http://127.0.0.1:${port}`, calls, log, printed };
}

export async function until(condition) {
  for (let i = 0; i < 100 && !condition(); i += 1) await sleep(50);
  assert.ok(condition(), String(condition));
}
