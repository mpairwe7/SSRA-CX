import { describe, expect, it } from "vitest";
import { getMessages, getTextDirection, ROADMAP_LOCALES } from "../src/index.js";

describe("@ssra/i18n 8-Locale South Sudan Catalog", () => {
  it("provides localized UI catalogs across all 8 ROADMAP_LOCALES and RTL for Arabic", () => {
    expect(ROADMAP_LOCALES).toHaveLength(8);
    expect(getTextDirection("ar")).toBe("rtl");
    for (const loc of ROADMAP_LOCALES) {
      const msg = getMessages(loc);
      expect(msg.appTitle).toContain("SSRA");
      expect(msg.cashFreeBanner).toContain("https://etax.nra.gov.ss/");
    }
  });
});

describe("@ssra/i18n promises no officer contact (OQ-010)", () => {
  const contact =
    "This assistant cannot pass your request to an officer yet. Please contact SSRA yourself through https://etax.nra.gov.ss/.";
  const contactAr =
    "لا يستطيع هذا المساعد حالياً إحالة طلبك إلى موظف. تواصل مع الهيئة بنفسك عبر https://etax.nra.gov.ss/.";

  it("says in every locale that a request is not passed on, and offers no officer conversation", () => {
    for (const loc of ROADMAP_LOCALES) {
      const msg = getMessages(loc);
      expect(msg.assistantDisclosure).toContain(loc === "ar" ? contactAr : contact);
      expect(msg.assistantDisclosure).not.toMatch(
        /request a human officer|tatlub muwazaf|يمكنك طلب|thiëëc|thiëc|bulö|ka sana|kwac ŋat/,
      );
    }
  });

  it("labels the button as contact information", () => {
    const labels = Object.fromEntries(
      ROADMAP_LOCALES.map((loc) => [loc, getMessages(loc).handoffButton]),
    );
    const en = "How to contact SSRA";
    expect(labels).toEqual({
      en,
      pga: "Kalim SSRA",
      ar: "تواصل مع الهيئة",
      din: en,
      nus: en,
      bfa: en,
      zne: en,
      shk: en,
    });
  });
});
