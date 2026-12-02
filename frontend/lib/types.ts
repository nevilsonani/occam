/**
 * The API's response shapes.
 *
 * Hand-written rather than generated, and kept narrow: these mirror
 * `backend/src/occam/api/schemas.py` exactly. The stored shape is the
 * contract, so where a field name looks awkward here it is because that is
 * what the server actually sends — renaming it on the client is how a console
 * ends up displaying a blank column nobody can explain.
 */

export interface ApiErrorBody {
  code: string;
  message: string;
  details: Record<string, unknown>;
  correlation_id: string | null;
}

export interface Page<T> {
  items: T[];
  count: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

// -- Auth -------------------------------------------------------------------

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in_seconds: number;
}

export interface WhoAmI {
  principal_id: string;
  tenant_id: string;
  kind: string;
  role: string;
  email: string;
  name: string;
  /** Effective scopes — the role's set intersected with any grants. */
  scopes: string[];
}

export interface ApiKeyCreated {
  api_key_id: string;
  name: string;
  role: string;
  /** Shown exactly once. Only a hash is stored server-side. */
  secret: string;
  created_at: string;
}

// -- Investigations ---------------------------------------------------------

export type Polarity = "supports" | "refutes" | "neutral";

export interface Evidence {
  evidence_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  result_digest: string;
  summary: string;
  polarity: Polarity;
  weight: number;
  service: string | null;
  /** Rendered form of the call, so a reader can re-run it by hand. */
  citation: string;
}

export interface Hypothesis {
  hypothesis_id: string;
  cause_class: string;
  service: string;
  statement: string;
  prior: number;
  confidence: number;
  status: string;
  falsification_probe: string;
  evidence: Evidence[];
}

export interface Step {
  sequence: number;
  phase: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  result_digest: string;
  duration_ms: number;
  repeat: boolean;
  error: string | null;
}

export interface Finding {
  finding_id: string;
  statement: string;
  evidence_ids: string[];
  confidence: number;
}

export interface Investigation {
  investigation_id: string;
  incident_id: string;
  status: string;
  phase: string;
  verdict: string | null;
  engine_used: string;
  narrative: string;
  /** Why the run ended. A budget stop must not read like a conclusion. */
  stopped_because: string;
  budget: Record<string, number>;
  hypotheses: Hypothesis[];
  findings: Finding[];
  trajectory: Step[];
  started_at: string | null;
  finished_at: string | null;
}

export interface Incident {
  incident_id: string;
  title: string;
  symptom: string;
  status: string;
  severity: string;
  window_start: string;
  window_end: string;
  affected_services: string[];
  opened_by: string;
  opened_at: string;
  resolved_at: string | null;
  confirmed_cause_class: string | null;
  confirmed_service: string | null;
  investigation_ids: string[];
}

export interface IncidentWithInvestigation {
  incident: Incident;
  investigation: Investigation | null;
}

export interface VerificationResult {
  evidence_id: string;
  tool_name?: string;
  status: "reproduced" | "diverged" | "replay_failed" | "tool_unavailable";
  detail?: string;
}

export interface VerificationReport {
  investigation_id: string;
  evidence_checked: number;
  reproduced: number;
  all_citations_hold: boolean;
  results: VerificationResult[];
}

// -- Telemetry --------------------------------------------------------------

export interface LogSearchHit {
  timestamp: string;
  service: string;
  severity: string;
  message: string;
  template_id: string | null;
}

export interface LogSearchResponse {
  total: number;
  returned: number;
  events: LogSearchHit[];
}

export interface IngestResponse {
  accepted: number;
  rejected: number;
  new_templates: number;
  services: string[];
  notes: string[];
}

export interface TopologyResponse {
  services: number;
  edges: number;
}

// -- System and evaluation --------------------------------------------------

export interface Readiness {
  status: string;
  database: string;
  reasoning_engine: string;
  /** What actually answers a health check, not what is configured. */
  engines_available: string[];
  configuration_problems: string[];
}

export interface EvaluationMetrics {
  engine: string;
  cases: number;
  diagnostic_cases: number;
  quiet_cases: number;
  top1_accuracy: number;
  cause_accuracy: number;
  service_accuracy: number;
  top3_accuracy: number;
  abstention_accuracy: number;
  evidence_precision: number;
  evidence_recall: number;
  tool_recall: number;
  tool_precision: number;
  hallucination_rate: number;
  mean_steps: number;
  mean_seconds: number;
  budget_exhaustion_rate: number;
}

export interface EvaluationRun {
  engine: string;
  metrics: EvaluationMetrics;
  report: string;
}
