import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const EVAL_REPORT_PATH = path.resolve(__dirname, "../../evals/reports/latest-eval-report.json");
const LAUNCH_GATES_PATH = path.resolve(__dirname, "../../evals/rubrics/launch-gates.yaml");

let cachedEntry = null;

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function parseLaunchGatesYaml(yamlText) {
  let rubricVersion = "";
  const gates = {};
  let inGatesSection = false;
  let gatesIndent = -1;

  for (const rawLine of yamlText.split(/\r?\n/)) {
    const noComment = rawLine.replace(/#.*$/, "");
    if (!noComment.trim()) continue;
    const indent = noComment.length - noComment.trimStart().length;
    const trimmed = noComment.trim();

    if (indent === 0) {
      inGatesSection = false;
      gatesIndent = -1;
      const verMatch = /^version:\s*["']?([^"'\s]+)["']?\s*$/.exec(trimmed);
      if (verMatch) {
        rubricVersion = verMatch[1];
        continue;
      }
      if (trimmed === "gates:") {
        inGatesSection = true;
        gatesIndent = 0;
      }
      continue;
    }

    if (inGatesSection && indent > gatesIndent) {
      const kv = /^([a-z0-9_]+):\s*["']?(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)["']?\s*$/.exec(trimmed);
      if (kv) {
        const num = Number(kv[2]);
        if (Number.isFinite(num)) {
          gates[kv[1]] = num;
        }
      }
    }
  }

  return { rubricVersion, gates };
}

export function loadEvalSummaryFromRepo() {
  try {
    const reportStat = fs.statSync(EVAL_REPORT_PATH);
    const gatesStat = fs.statSync(LAUNCH_GATES_PATH);
    if (
      cachedEntry &&
      cachedEntry.reportMtimeMs === reportStat.mtimeMs &&
      cachedEntry.gatesMtimeMs === gatesStat.mtimeMs
    ) {
      return cachedEntry.summary;
    }

    const reportRaw = JSON.parse(fs.readFileSync(EVAL_REPORT_PATH, "utf-8"));
    const gatesRaw = fs.readFileSync(LAUNCH_GATES_PATH, "utf-8");
    if (!isPlainObject(reportRaw)) return null;

    const { rubricVersion: yamlVersion, gates } = parseLaunchGatesYaml(gatesRaw);
    const reportVersion =
      typeof reportRaw.rubric_version === "string" ? reportRaw.rubric_version : "";
    if (!yamlVersion || reportVersion !== yamlVersion || Object.keys(gates).length === 0) {
      return null;
    }

    const totalItems =
      typeof reportRaw.dataset_total_items === "number" &&
      Number.isFinite(reportRaw.dataset_total_items)
        ? reportRaw.dataset_total_items
        : 0;
    const diverseItems =
      typeof reportRaw.diverse_dataset_items === "number" &&
      Number.isFinite(reportRaw.diverse_dataset_items)
        ? reportRaw.diverse_dataset_items
        : 0;

    const summary = {
      rubric_version: reportVersion,
      snapshot_version:
        typeof reportRaw.snapshot_version === "string" ? reportRaw.snapshot_version : "",
      dataset_total_items: totalItems,
      diverse_dataset_items: diverseItems,
      live_stochastic_llm_pass_at_5_status:
        typeof reportRaw.live_stochastic_llm_pass_at_5_status === "string"
          ? reportRaw.live_stochastic_llm_pass_at_5_status
          : "UNAVAILABLE",
      locale_counts: isPlainObject(reportRaw.locale_counts) ? reportRaw.locale_counts : {},
      metrics: isPlainObject(reportRaw.metrics) ? reportRaw.metrics : {},
      gates,
    };
    cachedEntry = {
      reportMtimeMs: reportStat.mtimeMs,
      gatesMtimeMs: gatesStat.mtimeMs,
      summary,
    };
    return summary;
  } catch (err) {
    process.stderr.write(
      `[ssra-eval-summary] unavailable: ${err instanceof Error ? err.message : String(err)}\n`,
    );
    return null;
  }
}
