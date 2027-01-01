import assert from "node:assert/strict";
import { test } from "node:test";
import { createRequestLimiter } from "../request-limits.js";

function setup(env = {}, options = {}) {
  const clock = { ms: 1_000 };
  const lines = [];
  const limiter = createRequestLimiter({
    env,
    now: () => clock.ms,
    log: (line) => lines.push(line),
    ...options,
  });
  return { clock, lines, limiter };
}

function request(remoteAddress, forwardedFor) {
  return {
    socket: { remoteAddress },
    headers: forwardedFor === undefined ? {} : { "x-forwarded-for": forwardedFor },
  };
}

/** How many of `count` immediate requests pass. */
function passed(limiter, count, makeRequest, group = "turns") {
  let ok = 0;
  for (let i = 0; i < count; i += 1) {
    if (limiter.retryAfter(makeRequest(i), group) === 0) ok += 1;
  }
  return ok;
}

test("a bucket gives its burst, then refills with the clock", () => {
  const { clock, limiter } = setup({
    SSRA_LIMIT_TURNS_BURST: "3",
    SSRA_LIMIT_TURNS_PER_MINUTE: "6",
  });
  const visitor = () => request("10.0.0.1");
  assert.equal(passed(limiter, 5, visitor), 3);
  assert.equal(limiter.retryAfter(visitor(), "turns"), 10);
  clock.ms += 9_000;
  assert.equal(limiter.retryAfter(visitor(), "turns"), 1);
  clock.ms += 1_000;
  assert.equal(limiter.retryAfter(visitor(), "turns"), 0);
  clock.ms += 3_600_000;
  assert.equal(passed(limiter, 5, visitor), 3, "a long pause fills the bucket only to its burst");
});

test("each client and each route group has its own bucket", () => {
  const { limiter } = setup({ SSRA_LIMIT_TURNS_BURST: "1", SSRA_LIMIT_VOICE_BURST: "1" });
  assert.equal(limiter.retryAfter(request("10.0.0.1"), "turns"), 0);
  assert.ok(limiter.retryAfter(request("10.0.0.1"), "turns") > 0);
  assert.equal(limiter.retryAfter(request("10.0.0.1"), "voice"), 0);
  assert.equal(limiter.retryAfter(request("10.0.0.2"), "turns"), 0);
});

test("the default numbers pass three busy tabs and turn away a flood", () => {
  const { clock, limiter } = setup();
  const visitor = () => request("10.0.0.1");
  for (let second = 0; second < 60; second += 2) {
    assert.equal(passed(limiter, 3, visitor), 3, `after ${second} s`);
    clock.ms += 2_000;
  }
  const flooder = () => request("10.0.0.2");
  let ok = 0;
  for (let i = 0; i < 400; i += 1) {
    ok += passed(limiter, 1, flooder);
    clock.ms += 10;
  }
  assert.ok(ok > 0 && ok < 100, `${ok} of 400 passed`);
});

test("invalid numbers fall back to the defaults", () => {
  const visitor = () => request("10.0.0.1");
  const burst = passed(setup().limiter, 1_000, visitor);
  for (const value of ["", "0", "-5", "1.5", "many", "1e3", "99999999999"]) {
    const { limiter } = setup({
      SSRA_LIMIT_TURNS_BURST: value,
      SSRA_LIMIT_TURNS_PER_MINUTE: value,
    });
    assert.equal(passed(limiter, 1_000, visitor), burst, `"${value}"`);
  }
});

test("the store keeps a fixed number of buckets and drops the one unused for longest", () => {
  const { limiter } = setup({ SSRA_LIMIT_TURNS_BURST: "1" }, { maxBuckets: 3 });
  for (const last of [1, 2, 3]) limiter.retryAfter(request(`10.0.0.${last}`), "turns");
  assert.ok(limiter.retryAfter(request("10.0.0.1"), "turns") > 0);
  limiter.retryAfter(request("10.0.0.4"), "turns");
  assert.equal(limiter.bucketCount(), 3);
  assert.ok(limiter.retryAfter(request("10.0.0.1"), "turns") > 0, "a recent client is kept");
  assert.equal(limiter.retryAfter(request("10.0.0.2"), "turns"), 0, "the oldest was dropped");
  passed(limiter, 500, (i) => request(`10.1.${i >> 8}.${i & 255}`));
  assert.equal(limiter.bucketCount(), 3);
});

test("slots are limited in total and per client, and each is given back once", () => {
  const { limiter } = setup({
    SSRA_LIMIT_CONCURRENT_CALLS: "3",
    SSRA_LIMIT_CONCURRENT_CALLS_PER_CLIENT: "2",
  });
  const release = limiter.takeSlot(request("10.0.0.1"));
  assert.ok(release);
  assert.ok(limiter.takeSlot(request("10.0.0.1")));
  assert.equal(limiter.takeSlot(request("10.0.0.1")), null, "one client leaves room for others");
  assert.ok(limiter.takeSlot(request("10.0.0.2")));
  assert.equal(limiter.takeSlot(request("10.0.0.3")), null, "the total is used up");
  release();
  release();
  assert.ok(limiter.takeSlot(request("10.0.0.3")));
  assert.equal(limiter.takeSlot(request("10.0.0.3")), null, "a second release frees nothing");
});

test("deletions have 8 slots of their own, whoever the client is", () => {
  const { limiter } = setup({ SSRA_LIMIT_CONCURRENT_CALLS: "1" });
  assert.ok(limiter.takeSlot(request("10.0.0.1")));
  const slots = Array.from({ length: 9 }, (_, i) =>
    limiter.takeSlot(request(`10.0.1.${i}`), "forget"),
  );
  assert.equal(slots.filter(Boolean).length, 8);
  assert.equal(limiter.takeSlot(request("10.0.0.2", "203.0.113.9"), "forget"), null);
  slots[0]();
  assert.equal(limiter.takeSlot(request("10.0.0.2")), null, "a deletion frees no slot for turns");
  assert.ok(limiter.takeSlot(request("10.0.0.2"), "forget"));
});

test("questions about files have 8 slots, and one visitor takes 2 at most", () => {
  const limiter = createRequestLimiter({ env: {} });
  const take = (client) => limiter.takeSlot(request(client), "fileQuestions");
  const own = [take("10.0.0.1"), take("10.0.0.1"), take("10.0.0.1")];
  assert.deepEqual(own.map(Boolean), [true, true, false]);
  for (const client of ["10.0.0.2", "10.0.0.3", "10.0.0.4"]) {
    assert.ok(take(client) && take(client), "others still get theirs");
  }
  assert.equal(take("10.0.0.5"), null);
  own[0]();
  assert.ok(take("10.0.0.5"));
});

test("documents have 3 tokens, 3 more each minute, and 2 slots for all visitors", () => {
  const { clock, limiter } = setup();
  const visitor = () => request("10.0.0.1");
  assert.equal(passed(limiter, 10, visitor, "documents"), 3);
  assert.equal(limiter.retryAfter(visitor(), "documents"), 20);
  clock.ms += 20_000;
  assert.equal(passed(limiter, 10, visitor, "documents"), 1);

  const set = setup({ SSRA_LIMIT_DOCUMENTS_BURST: "5", SSRA_LIMIT_DOCUMENTS_PER_MINUTE: "60" });
  assert.equal(passed(set.limiter, 10, visitor, "documents"), 5);
  assert.equal(set.limiter.retryAfter(visitor(), "documents"), 1);

  const release = limiter.takeSlot(request("10.0.0.1"), "documents");
  assert.ok(limiter.takeSlot(request("10.0.0.2"), "documents"));
  assert.equal(limiter.takeSlot(request("10.0.0.3"), "documents"), null);
  assert.ok(limiter.takeSlot(request("10.0.0.3")), "documents take no slot from turns");
  release();
  assert.ok(limiter.takeSlot(request("10.0.0.3"), "documents"));
});

test("the trusted hop counts from the right of X-Forwarded-For", () => {
  const env = { SSRA_LIMIT_TURNS_BURST: "1", SSRA_TRUSTED_PROXY_HOPS: "1" };
  const { limiter, lines } = setup(env);
  assert.equal(
    passed(limiter, 50, (i) => request("172.16.0.1", `6.6.6.${i}, 10.0.0.7`)),
    1,
    "changing the left entry does not give a new bucket",
  );
  assert.equal(limiter.retryAfter(request("172.16.0.1", "10.0.0.8"), "turns"), 0);
  assert.ok(limiter.retryAfter(request("172.16.0.9", "10.0.0.7"), "turns") > 0);
  assert.deepEqual(lines, []);

  const twoHops = setup({ ...env, SSRA_TRUSTED_PROXY_HOPS: "2" }).limiter;
  assert.equal(
    passed(twoHops, 20, (i) => request("172.16.0.1", `6.6.6.${i}, 10.0.0.7, 10.0.0.${i}`)),
    1,
  );
});

test("a header that is too short or holds no address falls back to the socket address", () => {
  const { limiter } = setup({ SSRA_LIMIT_TURNS_BURST: "1", SSRA_TRUSTED_PROXY_HOPS: "2" });
  const headers = ["6.6.6.6", "6.6.6.7", undefined, "", "unknown, 10.0.0.7", " , "];
  assert.equal(
    passed(limiter, headers.length, (i) => request("172.16.0.1", headers[i])),
    1,
  );
});

test("zero hops uses the socket address and ignores the header", () => {
  const { limiter, lines } = setup({ SSRA_LIMIT_TURNS_BURST: "1", SSRA_TRUSTED_PROXY_HOPS: "0" });
  assert.equal(
    passed(limiter, 20, (i) => request("172.16.0.1", `6.6.6.${i}`)),
    1,
  );
  assert.deepEqual(lines, []);
});

test("one IPv6 network and one mapped IPv4 address are one client", () => {
  const { limiter } = setup({ SSRA_LIMIT_TURNS_BURST: "1" });
  const same = ["2001:db8:0:1::1", "2001:db8::1:ffff:0:0:2", "2001:DB8:0:1:9::"];
  assert.equal(
    passed(limiter, same.length, (i) => request(same[i])),
    1,
  );
  assert.equal(limiter.retryAfter(request("2001:db8:0:2::1"), "turns"), 0);
  assert.equal(limiter.retryAfter(request("::ffff:10.0.0.1"), "turns"), 0);
  assert.ok(limiter.retryAfter(request("10.0.0.1"), "turns") > 0);
  assert.equal(limiter.retryAfter(request("::ffff:10.0.0.2"), "turns"), 0);
});

for (const hops of [undefined, "", "one", "-1"]) {
  test(`hops ${JSON.stringify(hops)} with a forwarded header applies only the total limits`, () => {
    const { limiter, lines } = setup({
      SSRA_LIMIT_TURNS_BURST: "1",
      SSRA_LIMIT_CONCURRENT_CALLS: "4",
      SSRA_LIMIT_CONCURRENT_CALLS_PER_CLIENT: "1",
      SSRA_TRUSTED_PROXY_HOPS: hops,
    });
    const shared = () => request("172.16.0.1", "203.0.113.9, 10.0.0.7");
    assert.equal(passed(limiter, 50, shared), 50);
    const slots = Array.from({ length: 5 }, () => limiter.takeSlot(shared()));
    assert.equal(slots.filter(Boolean).length, 4);
    assert.equal(limiter.bucketCount(), 0);
    assert.equal(lines.length, 1);
    assert.match(lines[0], /2 entries/);
    assert.match(lines[0], /SSRA_TRUSTED_PROXY_HOPS/);
    assert.doesNotMatch(lines[0], /203\.0|10\.0|172\.16/);
    // Without the header there is no proxy, so the socket address is the client.
    assert.equal(
      passed(limiter, 5, () => request("10.0.0.1")),
      1,
    );
  });
}

test("visitors who cannot be told apart share one larger sign-in limit", () => {
  const clock = { at: 0 };
  const limiter = createRequestLimiter({
    env: { SSRA_LIMIT_SIGN_IN_BURST: "2", SSRA_LIMIT_SIGN_IN_PER_MINUTE: "12" },
    now: () => clock.at,
    log: () => {},
  });
  // Another forwarded address does not help, because the sender can write that header.
  for (let n = 1; n <= 10; n += 1) {
    assert.equal(limiter.retryAfter(request("10.0.0.1", `203.0.113.${n}`), "signIn"), 0, `${n}`);
  }
  assert.equal(limiter.retryAfter(request("10.0.0.2", "203.0.113.99"), "signIn"), 1);
  assert.equal(
    limiter.retryAfter(request("10.0.0.1"), "signIn"),
    0,
    "a direct visitor has a limit of its own",
  );
  clock.at += 1_000;
  assert.equal(limiter.retryAfter(request("10.0.0.2", "203.0.113.99"), "signIn"), 0);
});
