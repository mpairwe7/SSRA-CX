/**
 * Staff Console Visual Document Inspection Viewer, Officer Call Brief Card & Wrap-Up Panel
 * (`apps/console/src/document-inspection.ts`).
 *
 * Ported from:
 * - `FinalYearProject/App/frontend/src/components/staff/DocumentInspectionViewer.tsx`
 * - `FinalYearProject/App/frontend/src/components/staff/calls/CallBriefCard.tsx`
 * - `FinalYearProject/App/frontend/src/components/staff/calls/WrapUpPanel.tsx`
 */

export interface BoundingBox {
  readonly x1: number;
  readonly y1: number;
  readonly x2: number;
  readonly y2: number;
}

export type ExtractedFieldDecision = "confirm_extracted" | "override_value";

/** Who decided about a field, and what the machine had read before the first decision. */
export interface ExtractedFieldReview {
  readonly decision: ExtractedFieldDecision;
  readonly reviewer_ref: string;
  readonly decided_at: string;
  readonly original_value: string;
  readonly original_confidence: number;
  readonly original_source: ExtractedDocumentField["source"];
  readonly original_status: ExtractedDocumentField["status"];
}

export interface ExtractedDocumentField {
  readonly id: string;
  readonly name: string;
  readonly value: string;
  /** What the model said about its own reading. A decision of a person does not change it. */
  readonly confidence: number;
  readonly source: "vector_glyph" | "ocr_inset" | "ruling_grid" | "vlm" | "manual";
  readonly status: "auto_use" | "use_with_warning" | "review_required";
  readonly page: number;
  readonly bbox?: BoundingBox | undefined;
  /** Why a person has to look at the value, in the fixed words of the document reader. */
  readonly doubts: readonly string[];
  /** What the value probably is. It is for a person to confirm and is never used by itself. */
  readonly suggestion: string | null;
  readonly review?: ExtractedFieldReview | undefined;
}

// A value with such a name points to a taxpayer or an account, so no machine reading is enough.
const IDENTITY_FIELD_NAMES: ReadonlySet<string> = new Set(["tin", "account_number"]);

/**
 * Build the visual state for the Staff Document Inspection Viewer (`DocumentInspectionViewer.tsx`),
 * including page clamping, zoom scaling, and whether the review can be completed: no field is
 * `review_required`, and a person has decided about each value that carries identity.
 */
export function buildStaffDocumentInspectionViewerState(params: {
  readonly documentName: string;
  readonly pageCount: number;
  readonly currentPage: number;
  readonly zoomLevel: number;
  readonly fields: readonly ExtractedDocumentField[];
}) {
  const safePageCount = Math.max(1, params.pageCount);
  const clampedPage = Math.max(1, Math.min(safePageCount, params.currentPage));
  const clampedZoom = Math.max(50, Math.min(200, params.zoomLevel));
  const pageFields = params.fields.filter((f) => f.page === clampedPage);
  const reviewRequiredCount = params.fields.filter((f) => f.status === "review_required").length;
  const isIdentityUndecided = params.fields.some(
    (f) => IDENTITY_FIELD_NAMES.has(f.name) && !f.review,
  );
  const autoUseCount = params.fields.filter((f) => f.status === "auto_use").length;

  return {
    documentName: params.documentName,
    pageBadge: `Page ${clampedPage} of ${safePageCount}`,
    currentPage: clampedPage,
    canPreviousPage: clampedPage > 1,
    canNextPage: clampedPage < safePageCount,
    zoomLevel: clampedZoom,
    canvasScaleTransform: `scale(${clampedZoom / 100})`,
    pageFields,
    reviewRequiredCount,
    autoUseCount,
    canCompleteDocumentReview: reviewRequiredCount === 0 && !isIdentityUndecided,
  };
}

const BIDI_CONTROL_RE = /[\u202A-\u202E\u2066-\u2069\u200E\u200F\u061C]/g;

const withoutBidiControls = (text: string) => text.replace(BIDI_CONTROL_RE, "").trim();

/**
 * Apply an officer's decision (`confirm_extracted` or `override_value`) to a field that was read from
 * a document. Unicode BiDi control characters are removed from the value.
 *
 * The result says who decided and when, and keeps what the machine had read. Without a reviewer, a
 * valid time and a value there is no decision. The field is then again as the machine had read it, also
 * after an earlier decision, and it needs a review.
 */
export function resolveExtractedFieldReview(
  field: ExtractedDocumentField,
  decision: ExtractedFieldDecision,
  by: { readonly reviewerRef: string; readonly decidedAt: Date },
  correctedValue = "",
): ExtractedDocumentField {
  const original = field.review ?? {
    original_value: field.value,
    original_confidence: field.confidence,
    original_source: field.source,
    original_status: field.status,
  };
  const isOverride = decision === "override_value";
  const value = withoutBidiControls(isOverride ? correctedValue : original.original_value);
  const reviewerRef = withoutBidiControls(by.reviewerRef);
  if (!value || !reviewerRef || Number.isNaN(by.decidedAt.getTime())) {
    const { review: _, ...undecided } = field;
    return {
      ...undecided,
      value: original.original_value,
      source: original.original_source,
      status: "review_required",
    };
  }
  return {
    ...field,
    value,
    source: isOverride ? "manual" : original.original_source,
    status: "auto_use",
    review: {
      ...original,
      decision,
      reviewer_ref: reviewerRef,
      decided_at: by.decidedAt.toISOString(),
    },
  };
}

export interface BriefClaimItem {
  readonly text: string;
  readonly turn_seqs: readonly number[];
}

export interface OfficerCallBriefModel {
  readonly why_officer?: BriefClaimItem | undefined;
  readonly caller_goal: BriefClaimItem;
  readonly ai_already_said: readonly BriefClaimItem[];
  readonly still_open: readonly BriefClaimItem[];
  readonly details_given: readonly {
    readonly label: string;
    readonly value: string;
    readonly turn_seqs: readonly number[];
  }[];
  readonly sentiment: "calm" | "confused" | "frustrated" | "distressed";
  readonly suggested_opener: string;
  readonly turns_covered: number;
  /** The model that wrote the brief; null when it was built by keyword rules. */
  readonly model: string | null;
  readonly fallback?: boolean | undefined;
}

export const RULE_BASED_BRIEF_ATTRIBUTION = "Built by keyword rules, not by a model";

export const MOOD_LABEL: Record<OfficerCallBriefModel["sentiment"], string> = {
  calm: "Calm",
  confused: "Confused",
  frustrated: "Frustrated",
  distressed: "Distressed",
};

export function buildCallBriefCardView(params: {
  readonly brief: OfficerCallBriefModel | null;
  readonly loading: boolean;
  readonly compact?: boolean | undefined;
  readonly expanded?: boolean | undefined;
}) {
  if (!params.brief) {
    return {
      mode: "pending" as const,
      statusText: params.loading
        ? "Writing the brief…"
        : "No brief yet — the caller has not said enough.",
      moodLabel: null,
      modelAttribution: null,
    };
  }
  if (params.compact && !params.expanded) {
    return {
      mode: "compact" as const,
      statusText: params.brief.caller_goal.text,
      moodLabel: MOOD_LABEL[params.brief.sentiment],
      modelAttribution: params.brief.model ?? RULE_BASED_BRIEF_ATTRIBUTION,
    };
  }
  return {
    mode: "full" as const,
    statusText: params.brief.caller_goal.text,
    moodLabel: MOOD_LABEL[params.brief.sentiment],
    modelAttribution: params.brief.fallback
      ? "no model answered — check the transcript"
      : (params.brief.model ?? RULE_BASED_BRIEF_ATTRIBUTION),
  };
}

export function validateWrapUpFormSubmission(params: {
  readonly note: string;
  readonly outcome: "resolved" | "escalated" | "callback_scheduled";
  readonly satisfaction: number | null;
  readonly notSaid: boolean;
  readonly aiRating?: number | null | undefined;
}): {
  readonly valid: boolean;
  readonly error: string | null;
  readonly payload?: {
    readonly note: string;
    readonly outcome: "resolved" | "escalated" | "callback_scheduled";
    readonly caller_satisfaction_status: "answered" | "not_said";
    readonly caller_satisfaction?: number | undefined;
    readonly rating?: number | undefined;
  };
} {
  if (!params.note.trim()) {
    return { valid: false, error: "Please provide a call wrap-up note" };
  }
  if (params.satisfaction == null && !params.notSaid) {
    return {
      valid: false,
      error: "Record how satisfied the caller said they were, or mark that they didn't say",
    };
  }
  if (
    !params.notSaid &&
    (params.satisfaction == null || params.satisfaction < 1 || params.satisfaction > 5)
  ) {
    return { valid: false, error: "Caller satisfaction must be between 1 and 5" };
  }
  return {
    valid: true,
    error: null,
    payload: {
      note: params.note.trim(),
      outcome: params.outcome,
      caller_satisfaction_status: params.notSaid ? "not_said" : "answered",
      ...(params.notSaid ? {} : { caller_satisfaction: params.satisfaction ?? undefined }),
      ...(params.aiRating != null ? { rating: params.aiRating } : {}),
    },
  };
}
