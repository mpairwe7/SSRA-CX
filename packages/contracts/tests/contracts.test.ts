import { describe, expect, it } from "vitest";
import {
  AnswerSchema,
  ConversationEventSchema,
  GenerativeUIComponentNameSchema,
  HandoffEnvelopeSchema,
  SCHEMA_BUNDLE_SHA256,
  TaxFactSchema,
} from "../src/index.js";

describe("@ssra/contracts schemas", () => {
  it("validates a canonical CloudEvents 1.0 ConversationEvent", () => {
    const parsed = ConversationEventSchema.parse({
      specversion: "1.0",
      id: "01929540-0000-7000-8000-000000000001",
      source: "urn:ssra:channel:web",
      type: "ssra.conversation.message.v1",
      subject: "thr_01929540",
      time: "2026-10-16T08:00:00Z",
      datacontenttype: "application/json",
      data: {
        locale: "en",
        channel: "web",
        parts: [{ kind: "text", value: "How do I register for a TIN on eTax?" }],
        capabilities: {
          max_len: 4096,
          rich_ui: true,
          buttons: true,
          media: false,
          latency_budget_ms: 6000,
          async_only: false,
        },
      },
    });
    expect(parsed.subject).toBe("thr_01929540");
    expect(SCHEMA_BUNDLE_SHA256).toHaveLength(64);
  });

  it("allows only the 7 registered Generative UI component names", () => {
    expect(GenerativeUIComponentNameSchema.options).toEqual([
      "BalanceCard",
      "FilingStatusTimeline",
      "PaymentInstructionsCard",
      "CalculatorForm",
      "CitationList",
      "ConfirmActionSheet",
      "HandoffCard",
    ]);
    expect(() => GenerativeUIComponentNameSchema.parse("ArbitraryScriptWidget")).toThrow();
  });

  it("validates Answer numeric provenance and TaxFact contracts", () => {
    const answer = AnswerSchema.parse({
      segments: [
        {
          text: "Monthly PAYE returns are due by day 15 of the following month.",
          citation_ids: ["cit_1"],
        },
      ],
      citations: [
        {
          id: "cit_1",
          snapshot_version: "2026.10.1",
          doc_title: "South Sudan Taxation Act 2009 (as amended)",
          section_anchor: "Part-IV-Sec-18-PAYE-Filing",
          effective_from: "2024-07-01",
        },
      ],
      numbers: [
        {
          value: "15",
          unit: "DAY_OF_MONTH",
          source_ref: "paye.filing.deadline_day",
        },
      ],
      ui_component: null,
      is_estimate: false,
      abstained: false,
    });
    expect(answer.numbers[0]?.source_ref).toBe("paye.filing.deadline_day");

    const fact = TaxFactSchema.parse({
      key: "paye.filing.deadline_day",
      value: "15",
      unit: "DAY_OF_MONTH",
      currency: "NONE",
      applies_to: "All employers withholding PAYE in South Sudan",
      effective_from: "2024-07-01",
      effective_to: null,
      legal_ref: "Taxation Act 2009 as amended, Part IV Section 18",
      approved_by: "SSRA Legal Directorate (Seed v2026.10.1)",
      version: "2026.10.1",
    });
    expect(fact.key).toBe("paye.filing.deadline_day");
  });

  it("refuses a handoff envelope with the taxpayer's own reference or an older version", () => {
    const envelope = {
      envelope_version: "3.0",
      ticket: {
        conversation_id: "thr_1",
        reason: "USER_REQUEST",
        queue: "DOMESTIC_TAX",
        summary: "s",
        citations: [],
        priority: "NORMAL",
      },
      source_channel: "web",
      target_channel: "console",
      locale: "en",
      language_state: "LOCKED",
      subject_ref_masked: "••••1234",
      auth_level: "T1_TIN_BOUND",
      affective_state: {
        primary_emotion: "calm",
        intensity: 0.1,
        frustration_velocity: 0,
        urgency_level: "normal",
        signals: [],
        recommended_tone: "standard_clear",
      },
      verified_tool_artifacts: [],
      plan_digest: "a".repeat(64),
      goals: [{ goal_id: "g1", intent: "get_balance", state: "open", reason: "not_run" }],
      evidence_ids: ["art_1"],
      limits_reached: false,
      suggested_opener: "",
      return_to_ai_eligible: true,
    };
    expect(HandoffEnvelopeSchema.parse(envelope).goals[0]?.state).toBe("open");
    for (const broken of [
      { subject_ref_masked: "sub_taxpayer_amina_01" },
      { subject_ref_masked: "1002001234" },
      { subject_ref_masked: "••••1002001234" },
      { envelope_version: "2.0" },
      { goals: [{ goal_id: "g1", intent: "get_balance", state: "done" }] },
    ]) {
      expect(HandoffEnvelopeSchema.safeParse({ ...envelope, ...broken }).success).toBe(false);
    }
  });
});
