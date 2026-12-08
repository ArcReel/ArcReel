
export const EXIT = {
  PASS: 0,
  BLOCKING: 1,
  INVALID: 2,
  INCOMPLETE: 3,
  UNHEALTHY: 4,
};

const CELL = String.raw`(?:light|dark)\/\d+x\d+`;

export const BASELINE = [
  {
    id: "B-2",
    kind: "control_resting_affordance",
    where: new RegExp(String.raw`^${CELL}\/episode$`),
    detail: (d) => d?.el === "textarea[本集原文]" && d.frame === "self" && Array.isArray(d.cues) && d.cues.length === 0,
  },
  {
    id: "B-3",
    kind: "network_or_console",
    where: new RegExp(String.raw`^(?:seed|${CELL}|${CELL}-narrow)$`),
    detail: /^HTTP 422 GET \/api\/v1\/projects\/[^/]+\/video-capabilities$/,
  },
];

const detailText = (detail) => (typeof detail === "string" ? detail : JSON.stringify(detail));

export function matchBaseline(finding, baseline = BASELINE) {
  return (
    baseline.find(
      (b) =>
        b.kind === finding.kind &&
        b.where.test(finding.where) &&
        (typeof b.detail === "function" ? b.detail(finding.detail) : b.detail.test(detailText(finding.detail))),
    ) ?? null
  );
}

export function classify(findings, baseline = BASELINE) {
  const blocking = [];
  const known = [];
  for (const f of findings) {
    const hit = matchBaseline(f, baseline);
    if (hit) known.push({ ...f, baseline_id: hit.id });
    else blocking.push(f);
  }
  return { blocking, baseline: known };
}

export function coverage(requested, completed) {
  const done = new Set(completed);
  const missing = requested.filter((unit) => !done.has(unit));
  return { requested: requested.length, completed: requested.length - missing.length, missing, complete: missing.length === 0 };
}

export function verdict({ findings, requested, completed, aborted = false, baseline = BASELINE }) {
  const { blocking, baseline: known } = classify(findings, baseline);
  const cov = coverage(requested, completed);
  let status = "pass";
  let exitCode = EXIT.PASS;
  if (aborted) [status, exitCode] = ["aborted_unhealthy", EXIT.UNHEALTHY];
  else if (!cov.complete) [status, exitCode] = ["incomplete", EXIT.INCOMPLETE];
  else if (blocking.length > 0) [status, exitCode] = ["blocking", EXIT.BLOCKING];
  return {
    status,
    exit_code: exitCode,
    blocking_count: blocking.length,
    baseline_count: known.length,
    coverage_complete: cov.complete && !aborted,
    coverage: cov,
    blocking,
    baseline: known,
  };
}
