/**
 * Request limits of the public web server: a token bucket for each client and route group, and a
 * limit on the calls that are open at one time, in total and for each client. Deletions and feedback
 * have a small limit of open calls of their own, so busy chat never blocks them. Documents have one
 * too, because one document takes much memory and up to two minutes.
 *
 * Everything lives in the memory of one process. Client addresses are never logged.
 */

import net from "node:net";

const MAX_BUCKETS = 10_000;
const MAX_OPEN_FORGET_CALLS = 8;
const MAX_OPEN_DOCUMENTS = 2;
// The core API answers 8 questions about files at once, for all visitors.
const MAX_OPEN_FILE_QUESTIONS = 8;
const MAX_OPEN_FILE_QUESTIONS_PER_CLIENT = 2;
const MAX_SETTING = 1_000_000;
const MAX_PROXY_HOPS = 10;
const SHARED_SIGN_IN_FACTOR = 5;

function integerSetting(value, { min, max, fallback }) {
  const text = String(value ?? "").trim();
  const parsed = /^\d{1,9}$/.test(text) ? Number(text) : Number.NaN;
  return parsed >= min && parsed <= max ? parsed : fallback;
}

/** One client for each IPv4 address and for each IPv6 /64 network, which is what one line gets. */
function clientKey(address) {
  const text = String(address ?? "")
    .trim()
    .toLowerCase()
    .replace(/^::ffff:(?=\d+\.)/, "");
  if (net.isIP(text) !== 6) return net.isIP(text) === 4 ? text : null;
  const [head, tail] = text.split("::");
  const groups = head ? head.split(":") : [];
  if (tail !== undefined) {
    const last = tail ? tail.split(":") : [];
    while (groups.length + last.length < 8) groups.push("0");
    groups.push(...last);
  }
  return `${groups
    .slice(0, 4)
    .map((group) => Number.parseInt(group, 16).toString(16))
    .join(":")}::/64`;
}

/**
 * @param {object} [options]
 * @param {Record<string, string | undefined>} [options.env]
 * @param {() => number} [options.now] A clock in milliseconds that never goes back.
 * @param {(line: string) => void} [options.log]
 * @param {number} [options.maxBuckets]
 */
export function createRequestLimiter({
  env = process.env,
  now = () => performance.now(),
  log = (line) => process.stderr.write(line),
  maxBuckets = MAX_BUCKETS,
} = {}) {
  const limit = (name, fallback) =>
    integerSetting(env[name], { min: 1, max: MAX_SETTING, fallback });
  const bucketLimits = (burst, perMinute) => ({ burst, perMs: perMinute / 60_000 });
  const groups = {
    turns: bucketLimits(
      limit("SSRA_LIMIT_TURNS_BURST", 60),
      limit("SSRA_LIMIT_TURNS_PER_MINUTE", 120),
    ),
    voice: bucketLimits(
      limit("SSRA_LIMIT_VOICE_BURST", 30),
      limit("SSRA_LIMIT_VOICE_PER_MINUTE", 60),
    ),
    signIn: bucketLimits(
      limit("SSRA_LIMIT_SIGN_IN_BURST", 40),
      limit("SSRA_LIMIT_SIGN_IN_PER_MINUTE", 60),
    ),
    forget: bucketLimits(
      limit("SSRA_LIMIT_FORGET_BURST", 20),
      limit("SSRA_LIMIT_FORGET_PER_MINUTE", 30),
    ),
    documents: bucketLimits(
      limit("SSRA_LIMIT_DOCUMENTS_BURST", 3),
      limit("SSRA_LIMIT_DOCUMENTS_PER_MINUTE", 3),
    ),
  };
  const sharedSignIn = {
    burst: groups.signIn.burst * SHARED_SIGN_IN_FACTOR,
    perMs: groups.signIn.perMs * SHARED_SIGN_IN_FACTOR,
  };
  // Below the runtime's 40 worker threads, so its health checks and deletions still get one.
  const maxSlots = limit("SSRA_LIMIT_CONCURRENT_CALLS", 32);
  const maxSlotsPerClient = limit("SSRA_LIMIT_CONCURRENT_CALLS_PER_CLIENT", 8);
  const slotPool = (max, maxPerClient) => ({ max, maxPerClient, inUse: 0, byClient: new Map() });
  const slotPools = {
    turns: slotPool(maxSlots, maxSlotsPerClient), // Voice too.
    forget: slotPool(MAX_OPEN_FORGET_CALLS, MAX_OPEN_FORGET_CALLS), // Feedback too.
    documents: slotPool(MAX_OPEN_DOCUMENTS, MAX_OPEN_DOCUMENTS),
    fileQuestions: slotPool(MAX_OPEN_FILE_QUESTIONS, MAX_OPEN_FILE_QUESTIONS_PER_CLIENT),
  };
  const trustedHops = integerSetting(env.SSRA_TRUSTED_PROXY_HOPS, {
    min: 0,
    max: MAX_PROXY_HOPS,
    fallback: null,
  });

  const buckets = new Map(); // Oldest use first.
  let hasLoggedProxy = false;

  /** `null` means that this request cannot be told apart from those of other visitors. */
  function clientOf(req) {
    const socketClient = clientKey(req.socket.remoteAddress) ?? "unknown";
    const header = req.headers["x-forwarded-for"];
    if (header === undefined || trustedHops === 0) return socketClient;
    const entries = String(header).split(",");
    if (trustedHops === null) {
      if (!hasLoggedProxy) {
        hasLoggedProxy = true;
        log(
          `ssra-web: X-Forwarded-For has ${entries.length} entries and SSRA_TRUSTED_PROXY_HOPS is not set, so only the total limits apply to forwarded requests\n`,
        );
      }
      return null;
    }
    return clientKey(entries.at(-trustedHops)) ?? socketClient;
  }

  return {
    /** Uses one token. Returns 0 when the request may pass, else the seconds to wait. */
    retryAfter(req, groupName) {
      const client = clientOf(req);
      // The other groups have a total limit on open calls. Sign-in has none, so visitors who cannot
      // be told apart share one larger bucket.
      if (client === null && groupName !== "signIn") return 0;
      const { burst, perMs } = client === null ? sharedSignIn : groups[groupName];
      const key = `${groupName} ${client ?? "forwarded"}`;
      const at = now();
      const known = buckets.get(key);
      const tokens = known ? Math.min(burst, known.tokens + (at - known.at) * perMs) : burst;
      const mayPass = tokens >= 1;
      buckets.delete(key);
      if (buckets.size >= maxBuckets) buckets.delete(buckets.keys().next().value);
      buckets.set(key, { tokens: mayPass ? tokens - 1 : tokens, at });
      return mayPass ? 0 : Math.max(1, Math.ceil((1 - tokens) / perMs / 1_000));
    },

    /** Returns a function that gives the slot back, or `null` when no slot is free. */
    takeSlot(req, poolName = "turns") {
      const client = clientOf(req);
      const pool = slotPools[poolName];
      const ofClient = pool.byClient.get(client) ?? 0;
      if (pool.inUse >= pool.max || (client !== null && ofClient >= pool.maxPerClient)) return null;
      pool.inUse += 1;
      pool.byClient.set(client, ofClient + 1);
      let isHeld = true;
      return () => {
        if (!isHeld) return;
        isHeld = false;
        pool.inUse -= 1;
        const left = pool.byClient.get(client) - 1;
        if (left > 0) pool.byClient.set(client, left);
        else pool.byClient.delete(client);
      };
    },

    bucketCount: () => buckets.size,
  };
}
