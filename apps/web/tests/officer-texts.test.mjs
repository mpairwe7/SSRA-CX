import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("../server.js", import.meta.url), "utf8");

test("the page offers no transfer, callback or staff queue (OQ-010)", () => {
  for (const phrase of [
    "Request an SSRA officer",
    "Request an officer",
    "Request a callback",
    "Callback guidance",
    "callback guidance",
    "Transferring ·",
    "Officer handoff",
    "Requesting an SSRA tax officer",
    "SSRA staff help",
    "speak with an SSRA",
  ]) {
    assert.ok(!source.includes(phrase), phrase);
  }
});

test("the card and the call screen show the officer notice", () => {
  const notice =
    "An SSRA officer has to handle this. This assistant cannot pass your request to an officer yet. Please contact SSRA yourself through ";
  assert.equal(source.split(notice).length - 1, 3);
  assert.ok(source.includes('setAttribute("aria-label", "How to contact SSRA")'));
});
