/**
 * Chat route group (`apps/web/src/app/[locale]/(chat)/page.ts`)
 */

import { type ResolvedGenerativeUI, resolveGenerativeUIComponent } from "@ssra/chat-ui";
import type { Answer, Citation } from "@ssra/contracts";

export interface WebTurnPresentation {
  readonly text: string;
  readonly citations: readonly Citation[];
  readonly isEstimate: boolean;
  readonly abstained: boolean;
  readonly ui: ResolvedGenerativeUI;
}

export function presentTurnAnswerForWeb(answer: Answer, lowDataMode = false): WebTurnPresentation {
  const fullText = answer.segments.map((s) => s.text).join(" ");
  const ui = resolveGenerativeUIComponent(answer.ui_component, fullText, { lowDataMode });
  return {
    text: fullText,
    citations: answer.citations,
    isEstimate: answer.is_estimate,
    abstained: answer.abstained,
    ui,
  };
}
