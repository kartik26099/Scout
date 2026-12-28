export type SessionStatus =
  | "analyzing"
  | "awaiting_agent"
  | "scoring"
  | "complete"
  | "error";

export type Blocker = {
  id: string;
  title: string;
  severity: "critical" | "warning" | "info" | string;
  evidence: string;
  fix: string;
};

export type Requirements = {
  language?: string | null;
  toolchains?: { key: string; label: string; constraint: string; source: string }[];
  runtime?: string | null;
  runtime_version?: string | null;
  runtime_constraint?: string | null;
  package_manager?: string | null;
  env_vars?: string[];
  services?: string[];
  packages?: string[];
  start_command?: string | null;
  install_command?: string | null;
  health_path?: string | null;
  health_port?: number | null;
  inferred?: boolean;
  manifests_found?: string[];
  notes?: string[];
};

export type Fingerprint = {
  os?: string;
  arch?: string;
  ram_mb?: number | null;
  disk_mb?: number | null;
  python?: string | null;
  node?: string | null;
  npm?: string | null;
  git?: string | null;
  docker?: string | null;
  runtime_checks?: { need: string; have: string; status: "ok" | "gap" | "warn"; source: string }[];
  tools?: string[];
  env_vars_present?: string[];
  env_vars_missing?: string[];
  services_running?: string[];
  services_missing?: string[];
};

export type InstallResult = {
  destination?: string | null;
  attempt_id?: string | null;
  attempted: boolean;
  ok?: boolean | null;
  logs?: string;
  diagnosis?: string | null;
  command?: string | null;
};

export type BootResult = {
  attempted: boolean;
  ok?: boolean | null;
  port?: number | null;
  health?: string | null;
  logs?: string;
  command?: string | null;
};

export type CrashFrame = {
  step: number;
  status: "ok" | "fail" | "warn" | "skip" | string;
  title: string;
  detail: string;
  would_see?: string;
  fix?: string;
  category?: string;
};

export type CrashPreview = {
  entrypoint?: string | null;
  summary?: string;
  predicted_fail_at?: number | null;
  engine?: string;
  frames: CrashFrame[];
};

export type DoctorReport = {
  checked: number;
  online: boolean;
  notes: string[];
  issues: {
    package: string;
    root: string;
    ecosystem: string;
    title: string;
    severity: "conflict" | "review";
    evidence: string[];
    fix: string;
  }[];
  links: { parent: string; child: string; spec: string; root: string; ecosystem: string }[];
};

export type EnvironmentReport = {
  score?: Session["score"];
  doctor?: DoctorReport | null;
  crash_preview?: CrashPreview | null;
  inventory?: boolean;
  destination?: string;
  destination_error?: string;
  notes: string[];
  items: {
    location: string;
    env_id?: string | null;
    scope?: "global" | "folder" | "managed" | "working";
    active?: boolean;
    inherits?: boolean;
    uses_path?: boolean;
    ecosystem: string;
    kind: string;
    version?: string | null;
    pin?: string | null;
    comparisons: {
      root: string;
      need?: string | null;
      runtime: string;
      selected?: boolean;
      readiness?: number;
      best?: boolean;
      tied?: boolean;
      reason?: string;
      pin_status: string;
      matched: number;
      checks: { name: string; need: string; have?: string | null; status: string }[];
    }[];
  }[];
};

export type Session = {
  target_path?: string | null;
  environments?: EnvironmentReport | null;
  doctor?: DoctorReport | null;
  session_id: string;
  repo_url: string;
  status: SessionStatus | string;
  owner?: string | null;
  repo?: string | null;
  source?: "github" | "local" | string;
  local_path?: string | null;
  requirements?: Requirements | null;
  fingerprint?: Fingerprint | null;
  install?: InstallResult | null;
  boot?: BootResult | null;
  crash_preview?: CrashPreview | null;
  score?: {
    percent: number;
    summary: string;
    blockers: Blocker[];
    status?: string;
    breakdown?: { label: string; weight: number; points: number; status: string; detail: string }[];
    change?: { delta: number; categories: string[] } | null;
    engine?: "heuristic" | "bedrock" | string;
  } | null;
  agent_command?: {
    posix: string;
    windows: string;
    local: string;
  } | null;
  error?: string | null;
};
