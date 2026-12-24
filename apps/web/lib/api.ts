/**
 * Typed client for the VMlab API.
 *
 * The access token is attached here and nowhere else. Note what is absent: no
 * tenant id is ever sent. The workspace a request applies to is derived from the
 * token server-side, so there is no client-side value that could be tampered
 * with to reach another retailer's data.
 */

import { createClient, type SupabaseClient } from "@supabase/supabase-js";

/**
 * Trailing slashes are stripped, because leaving one on is silent and awful.
 * A base URL entered as `https://api.example.com/` builds `…com//api/uploads`,
 * which matches no route, so FastAPI answers with its own `{"detail":"Not
 * Found"}` -- indistinguishable in the UI from a missing record, and nowhere
 * near the actual mistake. Every deployment surface that accepts a URL will
 * eventually be given one with a slash on the end; normalise it here once.
 */
const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/+$/, "");

/**
 * The Supabase client is built on first use rather than at module load.
 *
 * Constructing it eagerly throws when the environment is not configured, which
 * breaks the production build during prerendering -- Next evaluates every page
 * module at build time, where these variables legitimately may not be set. Lazy
 * construction also means a misconfigured deployment fails at the point someone
 * tries to sign in, with a clear message, rather than as an opaque build error.
 */
let client: SupabaseClient | null = null;

export function getSupabase(): SupabaseClient {
  if (client) return client;

  const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const key = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  if (!url || !key) {
    throw new Error(
      "Supabase is not configured. Set NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY.",
    );
  }
  client = createClient(url, key);
  return client;
}

export type Perspective = "creative_vm" | "retail_psychology" | "commercial";

export type SpecialistItem = {
  observation: string;
  recommendation: string;
  reason: string;
  confidence: number;
  severity: string;
  supporting_rule_ids: string[];
  /**
   * Perspectives that independently made this same point before the duplicate
   * was removed from their section. Optional because analyses stored before the
   * reconcile stage existed have no such field, and rendering `undefined` as
   * "also raised by nobody" would be a lie about old results.
   */
  also_raised_by?: Perspective[];
};

/**
 * How much of the review each specialist owns, as percentages totalling 100.
 *
 * The API validates this, so a mix that does not add up comes back as a 422
 * rather than being quietly rescaled -- which is why the slider component below
 * must keep the sum exact rather than leaving it to the server to sort out.
 */
export type Priorities = {
  creative_vm: number;
  retail_psychology: number;
  commercial: number;
};

export const PRIORITY_MIN = 10;
export const PRIORITY_MAX = 80;
export const PRIORITY_TOTAL = 100;

/** Matches default_priorities() in the API. The remainder has to land somewhere. */
export const BALANCED_PRIORITIES: Priorities = {
  creative_vm: 34,
  retail_psychology: 33,
  commercial: 33,
};

export type AnalysisSection = {
  perspective: Perspective;
  /** What the agent first said. Never overwritten. */
  items: SpecialistItem[];
  evidence_refs: unknown[];
  /** The agent's review revised after approved feedback; null until one exists. */
  revised_items: SpecialistItem[] | null;
  revision_status: "none" | "pending" | "complete" | "failed";
  revised_at: string | null;
};

export type PrioritisedAction = {
  rank: number;
  action: string;
  rationale: string;
  effort: "quick_win" | "moderate" | "major_change";
  confidence: number | null;
  priority_score: number | null;
  trade_off: string | null;
};

/** One step of a running analysis, as the server last saw it. */
export type ProgressStep = {
  state: "working" | "done" | "failed";
  /** What the step is doing, or what it produced once done. */
  detail: string | null;
  /** How long it has run, or took. */
  seconds?: number;
};

/** Left, top, right and bottom, in percent of the photo. */
export type PhotoBox = [number, number, number, number];

/** A thing a point is about, or the spot where something new belongs. */
export type PhotoMark = {
  at: PhotoBox;
  /** Where the advice wants it, if somewhere else. */
  to: PhotoBox | null;
  /** The outlines to cut it out of the photo along, in percent. Null if it only gets an arrow. */
  shape: [number, number][][] | null;
};

export type MarkedPoint = {
  /** Its rank in the review: the top actions come first. */
  n: number;
  kind: "move" | "take_away" | "add" | "turn" | "replace";
  caption: string;
  advice: string;
  /** What was seen in the photo. */
  why: string;
  /** Its rank among the top actions, 0 if it is none. */
  action: number;
  sources: string[];
  marks: PhotoMark[];
  /** A more important thing goes to the same spot, so this one slides only when it is chosen. */
  alone?: boolean;
};

export type Analysis = {
  id: string;
  status:
    | "pending" | "validating" | "extracting" | "retrieving"
    | "reasoning" | "synthesising" | "complete" | "failed";
  overall_summary: string | null;
  uncertainty_note: string | null;
  visual_evidence: Record<string, unknown> | null;
  stage_timings_ms: Record<string, number>;
  cost_usd: number | null;
  /** The mix this analysis ran with. `{}` for anything run before sliders existed. */
  priority_weights: Partial<Priorities>;
  /**
   * The picture of the changes: "none" for analyses made before it existed,
   * "pending" while it is being made after the review has completed.
   */
  image_status: "none" | "pending" | "complete" | "failed";
  /** Short-lived signed URLs; null until available. They expire after 15 minutes. */
  photo_url: string | null;
  generated_image_url: string | null;
  /**
   * Where in the photo each point belongs. Null if the picture is an AI edit of the
   * whole display instead, as for every analysis made before the marks existed.
   */
  image_changes: { size: [number, number]; points: MarkedPoint[] } | null;
  error_detail: string | null;
  created_at: string;
  completed_at: string | null;
  sections: AnalysisSection[];
  actions: PrioritisedAction[];
  /**
   * Live detail while the review runs, keyed by step ("evidence", "retrieve",
   * "plan", each perspective, "reconcile", "synthesise"). Null once it is over.
   */
  progress?: Record<string, ProgressStep> | null;
};

export type UploadResult = {
  upload_id: string;
  width: number;
  height: number;
  quality_flags: string[];
  low_confidence: boolean;
};

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function authHeaders(): Promise<HeadersInit> {
  const {
    data: { session },
  } = await getSupabase().auth.getSession();
  if (!session) throw new ApiError("Not signed in", 401);
  return { Authorization: `Bearer ${session.access_token}` };
}

async function handle<T>(response: Response): Promise<T> {
  if (!response.ok) {
    // FastAPI puts the human-readable reason in `detail`. Surfacing it matters
    // for uploads especially -- "the image is very dark" tells the user what to
    // do differently, where a generic failure does not.
    let detail = response.statusText;
    try {
      const body = await response.json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(detail, response.status);
  }
  return response.json() as Promise<T>;
}

export async function uploadImage(
  file: File,
  context: { displayType?: string; campaignObjective?: string; heroProduct?: string },
): Promise<UploadResult> {
  const form = new FormData();
  form.append("file", file);
  if (context.displayType) form.append("display_type", context.displayType);
  if (context.campaignObjective) form.append("campaign_objective", context.campaignObjective);
  if (context.heroProduct) form.append("hero_product", context.heroProduct);

  const response = await fetch(`${API_URL}/api/uploads`, {
    method: "POST",
    headers: await authHeaders(),
    body: form,
  });
  return handle<UploadResult>(response);
}

/**
 * Run the pipeline over a stored upload.
 *
 * Returns as soon as the row exists -- the graph keeps running server-side and
 * the caller polls getAnalysis. Only the id and initial status come back, not a
 * finished analysis.
 */
export async function createAnalysis(
  uploadId: string,
  priorities: Priorities = BALANCED_PRIORITIES,
): Promise<{ id: string; status: Analysis["status"] }> {
  const response = await fetch(`${API_URL}/api/analyses`, {
    method: "POST",
    headers: { ...(await authHeaders()), "Content-Type": "application/json" },
    body: JSON.stringify({ upload_id: uploadId, priorities }),
  });
  return handle<{ id: string; status: Analysis["status"] }>(response);
}

export async function listAnalyses(): Promise<Analysis[]> {
  const response = await fetch(`${API_URL}/api/analyses`, {
    headers: await authHeaders(),
  });
  return handle<Analysis[]>(response);
}

export async function getAnalysis(id: string): Promise<Analysis> {
  const response = await fetch(`${API_URL}/api/analyses/${id}`, {
    headers: await authHeaders(),
  });
  return handle<Analysis>(response);
}

export async function submitFeedback(
  analysisId: string,
  body: {
    /** Optional: a written comment on its own is valid feedback. */
    verdict?: "useful" | "partly_useful" | "not_useful";
    perspective?: Perspective;
    item_index?: number;
    action_rank?: number;
    correction?: string;
  },
): Promise<{ feedback_id: string }> {
  const response = await fetch(`${API_URL}/api/analyses/${analysisId}/feedback`, {
    method: "POST",
    headers: { ...(await authHeaders()), "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return handle<{ feedback_id: string }>(response);
}

/** Who is signed in, their workspace, and how much of today's allowance is left. */
export type Me = {
  email: string | null;
  display_name: string | null;
  role: "admin" | "user";
  workspace: string;
  /** Null means unlimited — the pilot workspaces. */
  daily_analysis_limit: number | null;
  used_today: number;
};

export async function getMe(): Promise<Me> {
  const response = await fetch(`${API_URL}/api/me`, { headers: await authHeaders() });
  return handle<Me>(response);
}

export type ApprovalStatus = "pending" | "approved" | "rejected";

/** One piece of feedback as an admin reviews it, with what it refers to. */
export type FeedbackRow = {
  id: string;
  analysis_id: string;
  perspective: Perspective | null;
  item_index: number | null;
  action_rank: number | null;
  verdict: "useful" | "partly_useful" | "not_useful" | null;
  correction: string | null;
  sentiment: "positive" | "neutral" | "negative" | null;
  sentiment_confidence: number | null;
  sentiment_reason: string | null;
  approval_status: ApprovalStatus;
  created_at: string;
  reviewed_at: string | null;
  submitted_by_name: string | null;
  item_text: string | null;
  action_text: string | null;
};

export async function listFeedback(status: ApprovalStatus): Promise<FeedbackRow[]> {
  const response = await fetch(`${API_URL}/api/feedback?status=${status}`, {
    headers: await authHeaders(),
  });
  return handle<FeedbackRow[]>(response);
}

/** Admins only; the API returns 403 for anyone else. */
export async function reviewFeedback(
  id: string,
  decision: "approved" | "rejected",
): Promise<{ id: string; approval_status: ApprovalStatus }> {
  const response = await fetch(`${API_URL}/api/feedback/${id}/review`, {
    method: "POST",
    headers: { ...(await authHeaders()), "Content-Type": "application/json" },
    body: JSON.stringify({ decision }),
  });
  return handle<{ id: string; approval_status: ApprovalStatus }>(response);
}

export type Brand = {
  brand_name: string | null;
  tone_of_voice: string | null;
  guidelines: string | null;
  colours: string[];
  fonts: string[];
  categories: string[];
};

export async function getBrand(): Promise<Partial<Brand>> {
  const response = await fetch(`${API_URL}/api/brand`, { headers: await authHeaders() });
  return handle<Partial<Brand>>(response);
}

/** Administrators only; the API returns 403 for standard users. */
export async function updateBrand(brand: Brand): Promise<{ brand_name: string }> {
  const response = await fetch(`${API_URL}/api/brand`, {
    method: "PUT",
    headers: { ...(await authHeaders()), "Content-Type": "application/json" },
    body: JSON.stringify(brand),
  });
  return handle<{ brand_name: string }>(response);
}

export const PERSPECTIVE_LABELS: Record<Perspective, string> = {
  creative_vm: "Creative / Visual Merchandising",
  retail_psychology: "Retail Psychology & Customer Behaviour",
  commercial: "Commercial Performance",
};

/**
 * What a higher slider buys, in the client's own words from the design deck.
 * Shown under each slider so the setting is self-explanatory on the screen
 * rather than in a help page nobody opens.
 */
export const PRIORITY_EFFECTS: Record<Perspective, string> = {
  creative_vm: "More on styling, composition and brand presentation",
  retail_psychology: "More on eye flow, attention and shopper behaviour",
  commercial: "More on hero products, pricing and offer clarity",
};

export const EFFORT_LABELS: Record<PrioritisedAction["effort"], string> = {
  quick_win: "Quick win",
  moderate: "Moderate",
  major_change: "Major change",
};

/**
 * Send a signed-out visitor to the welcome page. Called on mount by every page
 * that needs an account, so the check lives in one place.
 */
export async function requireSession(router: { replace: (href: string) => void }): Promise<boolean> {
  const { data } = await getSupabase().auth.getSession();
  if (!data.session) {
    router.replace("/welcome");
    return false;
  }
  return true;
}
