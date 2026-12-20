export interface OpsEvalSummaryOption {
  readonly rubric_version?: string | undefined;
  readonly snapshot_version?: string | undefined;
  readonly dataset_total_items?: number | undefined;
  readonly diverse_dataset_items?: number | undefined;
  readonly live_stochastic_llm_pass_at_5_status?: string | undefined;
  readonly locale_counts?: Readonly<Record<string, number>> | undefined;
  readonly metrics?: Readonly<Record<string, number>> | undefined;
  readonly gates?: Readonly<Record<string, number>> | undefined;
}

export interface RenderOpsDashboardOptions {
  readonly keycloakSsoEnabled?: boolean | undefined;
  readonly authError?: string | undefined;
  readonly nextPath?: string | undefined;
  readonly evalSummary?: OpsEvalSummaryOption | null | undefined;
}

export function renderOpsDashboardHtml(
  rawPathname: string,
  nonce: string,
  publicWebOrigin?: string,
  options?: RenderOpsDashboardOptions,
): string;
export function normalizeOpsRoute(pathname: string): string;
export function isOpsDashboardPath(pathname: string): boolean;
