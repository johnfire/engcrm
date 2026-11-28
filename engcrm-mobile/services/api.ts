import axios from "axios";
import { router } from "expo-router";
import { getSession } from "./auth";
import { SaleStatus } from "./saleStatus";
import { Server, serverForEmail } from "./reviewer-routing";
import { OrganizationStatus, PipelineStage } from "./organizationState";
import type { DealChip } from "./deals";
import { API_BASE, baseForServer } from "./api-origin";
import { unsafeApiPath } from "./route-params";

export { API_BASE } from "./api-origin";

export function buildHeaders(token: string | null): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  return headers;
}

export const client = axios.create({ baseURL: API_BASE });

client.interceptors.request.use(async (config) => {
  // Paths are built from route params, and engcrm:// links can carry anything; never let one
  // reach another API path or another host with the user's token.
  if (unsafeApiPath(config.url ?? "")) throw new Error("Unsafe request path refused");
  if (config.url === "/api/auth/token") return config;
  const { token, server } = await getSession();
  config.baseURL = baseForServer(server);
  if (token) config.headers["Authorization"] = `Bearer ${token}`;
  return config;
});

// A 401 from any endpoint except the login call itself means our stored token is
// gone — expired (now a 30-day window) or revoked server-side. Rather than let
// every screen blank out on its own failed fetch, drop the dead token and bounce
// to login so the user just re-authenticates. The login screen handles its own
// 401 (wrong password). redirectingToLogin de-dupes the burst of 401s when
// several screens fetch at once; a later success clears it for the next session.
let redirectingToLogin = false;
client.interceptors.response.use(
  (response) => {
    redirectingToLogin = false;
    return response;
  },
  async (error) => {
    const status = error?.response?.status;
    const url: string = error?.config?.url ?? "";
    if (status === 401 && !url.includes("/api/auth/token") && !redirectingToLogin) {
      redirectingToLogin = true;
      // Required here, not imported at the top: session-end reaches field mode, which
      // imports this file, so a top-level import would be a cycle.
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const { endSession } = require("./session-end") as typeof import("./session-end");
      await endSession();
      router.replace("/login");
    }
    return Promise.reject(error);
  },
);

// --- Auth ---
// engcrm uses per-user accounts: login with email + password.
export async function login(
  email: string,
  password: string,
  mfaCode = "",
): Promise<{ token: string; role: string; server: Server }> {
  const server = serverForEmail(email);
  const credentials = mfaCode ? { email, password, mfa_code: mfaCode } : { email, password };
  const resp = await client.post("/api/auth/token", credentials, { baseURL: baseForServer(server) });
  return { ...resp.data, server };
}

// --- Push ---
export async function registerPushToken(pushToken: string): Promise<void> {
  await client.post("/api/push/register", { token: pushToken });
}

// Who-am-I — called at app cold start and on every foreground transition so
// the account's ui_language (and role) stay close to the DB without a push
// having to arrive first. See engcrm-mobile/i18n/.
export async function fetchMe(): Promise<{ email: string; role: string; ui_language: string }> {
  const resp = await client.get("/api/auth/me");
  return resp.data;
}

// Updates the account's interface-language preference. Triggers a silent push
// (server-side) so any other signed-in device for this account refreshes too.
export async function updateLanguage(uiLanguage: string): Promise<{ ui_language: string }> {
  const resp = await client.patch("/api/account/language", { ui_language: uiLanguage });
  return resp.data;
}

// --- Help Centre ---
export interface HelpArticle {
  id: number;
  slug: string;
  category: string;
  surfaces: string[];
  title: string;
  summary: string;
  body: string;
}

export async function fetchHelp(query = ""): Promise<HelpArticle[]> {
  const resp = await client.get("/api/help", { params: { q: query } });
  return resp.data;
}

export async function sendHelpFeedback(articleId: number, helpful: boolean, comment = ""): Promise<void> {
  await client.post("/api/help/feedback", { article_id: articleId, helpful, comment });
}

export async function completeHelpTour(): Promise<void> {
  await client.post("/api/help/tour/complete");
}

export async function fetchHelpTourStatus(): Promise<{ completed: boolean }> {
  const resp = await client.get("/api/help/tour");
  return resp.data;
}

export interface AiBackends {
  cheap_llm: "deepseek-v4-flash" | "claude-haiku";
  smart_llm: "deepseek-v4-flash" | "claude";
}

export async function fetchAiBackends(): Promise<AiBackends> {
  const response = await client.get("/api/account/ai");
  return response.data;
}

export async function updateAiBackends(backends: AiBackends): Promise<AiBackends> {
  const response = await client.patch("/api/account/ai", backends);
  return response.data;
}

// Always resolves — the backend never reveals whether the email matched an
// account. Actual password reset happens via the emailed link, opened in the
// phone's browser (same /reset-password page the web app uses).
export async function requestPasswordReset(email: string): Promise<void> {
  await client.post("/api/auth/reset-request", { email });
}

// --- Approvals ---
export async function fetchApprovals(): Promise<Approval[]> {
  const resp = await client.get("/api/approvals");
  return resp.data;
}
export async function approveEmail(id: number): Promise<void> {
  await client.post(`/api/approvals/${id}/approve`);
}
export async function rejectEmail(id: number, reason: string): Promise<void> {
  await client.post(`/api/approvals/${id}/reject`, { reason });
}

// --- Inbox ---
export async function fetchInbox(): Promise<InboxMessage[]> {
  const resp = await client.get("/api/inbox");
  return resp.data;
}
export async function classifyMessage(
  id: number,
  classification: string,
): Promise<void> {
  await client.post(`/api/inbox/${id}/classify`, { classification });
}

// --- Contacts ---
import type { OrganizationSortKey, PersonSortKey } from "./listSortOptions";
export type { OrganizationSortKey, PersonSortKey };

export async function fetchOrganizations(params: {
  search?: string;
  stage?: string;
  status?: string;
  page?: number;
  sort?: OrganizationSortKey;
  dir?: "asc" | "desc";
  personal_priority?: string;
  linkedin?: string; // "1": organizations where I know someone on LinkedIn
  suppressed?: string; // a suppression flag, e.g. "do_not_contact"
  offer?: string; // an offer's slug: that pipeline only; "all": every offer, each deal in `deals`
}): Promise<Organization[]> {
  const resp = await client.get("/api/contacts", { params });
  return resp.data;
}
export async function fetchOrganization(id: number): Promise<OrganizationDetail> {
  const resp = await client.get(`/api/contacts/${id}`);
  return resp.data;
}

export async function updatePersonalPriority(
  id: number,
  priority: number | null,
): Promise<number | null> {
  const response = await client.put(`/api/contacts/${id}/personal-priority`, {
    priority,
  });
  return response.data.personal_priority ?? null;
}

export type ValueHorizon = "short-term" | "long-term";

const VALUE_FIELD: Record<ValueHorizon, "short_term_value" | "long_term_value"> = {
  "short-term": "short_term_value",
  "long-term": "long_term_value",
};

// Set (or, with null, clear) my private short- or long-term value of an organization or
// person (needs a personal account). Returns what the server stored.
export async function updateValueRating(
  owner: "organization" | "person",
  id: number,
  horizon: ValueHorizon,
  value: number | null,
): Promise<number | null> {
  const base = owner === "organization" ? "/api/contacts" : "/api/people";
  const resp = await client.put(`${base}/${id}/value/${horizon}`, { value });
  return resp.data[VALUE_FIELD[horizon]] ?? null;
}

// Run a fresh opportunity assessment for one organization (admin only, 403
// otherwise). Synchronous server-side — it fetches the company website and
// runs the LLM — so allow a generous timeout. Returns the stored analysis.
export async function runOpportunityAnalysis(
  id: number,
): Promise<OpportunityAnalysis | null> {
  const resp = await client.post(
    `/api/contacts/${id}/opportunity-analysis`,
    {},
    { timeout: 120000 },
  );
  return resp.data.opportunity_analysis ?? null;
}

// --- Activity ---
export async function fetchActivity(): Promise<AgentRun[]> {
  const resp = await client.get("/api/activity");
  return resp.data;
}

// --- Pipeline ---
// Run a single stage (research/scout/enrichment/opportunity/outreach/followup)
// or the whole city pipeline ("all"). Followup and opportunity are global and
// ignore city/level. For a city the server may answer "needs_confirmation" with
// spelling/variant candidates; resend the chosen name with confirmed: true.
export interface CityCandidate {
  name: string;
  state: string;
  type: string;
}
export type PipelineRunResult =
  | { status: "queued" }
  | { status: "needs_confirmation"; typed: string; candidates: CityCandidate[] };

export async function runPipelineStage(
  stage: string,
  opts: { city?: string; level?: number; country?: string; confirmed?: boolean } = {},
): Promise<PipelineRunResult> {
  const resp = await client.post(`/api/pipeline/${stage}/run`, {
    city: opts.city ?? "",
    level: opts.level ?? null,
    country: opts.country ?? "DE",
    confirmed: opts.confirmed ?? false,
  });
  if (resp.data?.status === "needs_confirmation") {
    return {
      status: "needs_confirmation",
      typed: resp.data.typed,
      candidates: resp.data.candidates ?? [],
    };
  }
  return { status: "queued" };
}

// --- Research overview (read-only city scan-status table — display parity with
// the web Research page). Shaped server-side by build_research_overview(). ---
export async function fetchResearchOverview(): Promise<ResearchOverview> {
  const resp = await client.get("/api/research/overview");
  return resp.data;
}

export interface ResearchScan {
  level: number;
  last_run_at: string | null;
  contacts_found: number | null;
  run_count: number | null;
  due_for_rerun: boolean | null;
  complete: boolean | null;
}

export interface ResearchLevel {
  level: number;
  scan: ResearchScan | null;
  emailed: number;
}

export interface ResearchCity {
  id: number;
  city: string | null;
  country: string | null;
  region: string | null;
  levels: ResearchLevel[];
  emailed_total: number;
  total_contacts: number;
  scanned_levels: number;
}

export interface ResearchOverview {
  cities: ResearchCity[];
  levels: number[];
  // JSON object keys are strings, so level_labels arrives keyed by "1".."10".
  level_labels: Record<string, string>;
  total: number;
  level1_done: number;
  unscanned: number;
  totals: { organizations: number; emailed: number };
}

// --- Areas (map-pick / GPS-radius scans) — the area equivalent of the
// research overview above; see /areas endpoints in gcrm/api/routers. ---
export async function scanArea(body: {
  lat: number;
  lon: number;
  radius_m: number;
  levels: number[];
  label?: string;
}): Promise<{ status: string; area_id: number; levels: number[] }> {
  const resp = await client.post("/api/areas/scan", body);
  return resp.data;
}

export async function fetchAreaOverview(): Promise<AreaOverview> {
  const resp = await client.get("/api/areas/");
  return resp.data;
}

export async function fetchAreaOrganizations(areaId: number): Promise<AreaOrganization[]> {
  const resp = await client.get(`/api/areas/${areaId}/organizations`);
  return resp.data.organizations;
}

export interface AreaScan {
  level: number;
  last_run_at: string | null;
  organizations_found: number;
  run_count: number;
  complete: boolean;
}

export interface Area {
  id: number;
  label: string | null;
  latitude: number;
  longitude: number;
  radius_m: number;
  city_id: number | null;
  city: string | null;
  country: string | null;
  created_at: string;
  scans: AreaScan[];
  scanned_levels: number[];
  total_contacts: number;
}

export interface AreaOverview {
  areas: Area[];
  levels: number[];
  level_labels: Record<string, string>;
  total: number;
}

export interface AreaOrganization {
  id: number;
  name: string;
  type: string | null;
  pipeline_stage: PipelineStage;
  status: OrganizationStatus;
  latitude: number;
  longitude: number;
  website: string | null;
  distance_m: number;
}

// --- Card capture ---
// Upload a card photo (multipart). Don't set Content-Type — RN sets the
// multipart boundary itself; overriding it drops the boundary and breaks parsing.
export async function captureCard(
  imageUri: string,
  gps?: { lat: number; lng: number },
): Promise<CaptureResult> {
  const form = new FormData();
  form.append("image", { uri: imageUri, name: "card.jpg", type: "image/jpeg" } as any);
  if (gps) {
    form.append("gps_lat", String(gps.lat));
    form.append("gps_lng", String(gps.lng));
  }
  const resp = await client.post("/api/cards", form, { timeout: 60000 });
  return resp.data;
}

export async function confirmCard(
  captureId: number,
  fields: CardFields,
  linkToContactId?: number | null,
  metInPerson = false,
): Promise<{ contact_id: number; capture_id: number; met_recorded: boolean | null }> {
  const resp = await client.post(`/api/cards/${captureId}/confirm`, {
    fields,
    link_to_contact_id: linkToContactId ?? null,
    met_in_person: metInPerson,
  });
  return resp.data;
}

export async function discardCard(captureId: number): Promise<void> {
  await client.post(`/api/cards/${captureId}/discard`);
}

export async function listPendingCards(): Promise<PendingCard[]> {
  const resp = await client.get("/api/cards", {
    params: { status: "pending_review" },
  });
  return resp.data;
}

// --- Sign capture (storefront sign -> business name -> Places match -> research) ---
// Same multipart shape as captureCard — don't set Content-Type, RN sets the boundary.
// `town` is the town the user says they are in: it narrows the Places search,
// and is the only location hint a library photo has.
export async function captureSign(
  imageUri: string,
  gps?: { lat: number; lng: number },
  town?: string,
): Promise<SignCaptureResult> {
  const form = new FormData();
  form.append("image", { uri: imageUri, name: "sign.jpg", type: "image/jpeg" } as any);
  if (gps) {
    form.append("gps_lat", String(gps.lat));
    form.append("gps_lng", String(gps.lng));
  }
  if (town?.trim()) form.append("town", town.trim());
  const resp = await client.post("/api/signs", form, { timeout: 60000 });
  return resp.data;
}

// What the user adds on the confirm screen. notes_recorded in the reply is
// null when there was nothing to log, false when logging the notes failed
// (the organization is saved either way).
export interface SignFirstContact {
  town?: string;
  notes?: string;
  metInPerson?: boolean;
}

export async function confirmSign(
  captureId: number,
  businessName: string,
  acceptPlace: boolean,
  linkToContactId?: number | null,
  firstContact: SignFirstContact = {},
): Promise<{ contact_id: number; capture_id: number; notes_recorded?: boolean | null }> {
  const resp = await client.post(`/api/signs/${captureId}/confirm`, {
    business_name: businessName,
    accept_place: acceptPlace,
    link_to_contact_id: linkToContactId ?? null,
    town: firstContact.town?.trim() ?? "",
    notes: firstContact.notes?.trim() ?? "",
    met_in_person: !!firstContact.metInPerson,
  });
  return resp.data;
}

export async function discardSign(captureId: number): Promise<void> {
  await client.post(`/api/signs/${captureId}/discard`);
}

// --- Types ---
export interface Approval {
  id: number;
  draft_subject: string;
  draft_body: string;
  created_at: string;
  contact_id: number;
  name: string;
  city: string;
  email: string;
  website: string | null;
}

export interface InboxMessage {
  id: number;
  from_email: string;
  subject: string;
  body: string;
  received_at: string;
  classification: string | null;
  contact_id: number | null;
  contact_name: string | null;
  city: string | null;
}

export interface Organization {
  /** Its deals for the offer the list asked for, or every offer's. */
  deals?: DealChip[];
  id: number;
  name: string;
  city: string;
  country: string;
  type: string;
  pipeline_stage: PipelineStage;
  status: OrganizationStatus;
  do_not_contact: boolean;
  email_bounced: boolean;
  research_exhausted: boolean;
  email: string | null;
  website: string | null;
  fit_score: number | null;
  flagged: boolean;
  starred: boolean;
  personal_priority: number | null;
  // My private short- and long-term value: 3 high .. 0 zero; null if unrated (absent on older servers).
  short_term_value?: number | null;
  long_term_value?: number | null;
  last_contact: string | null;
  created_at: string;
  // Confirmed LinkedIn connections at this organization; absent on older servers.
  linkedin_connection_count?: number;
}

// A LinkedIn connection as the organization screen needs them. `possible` are
// unconfirmed: their LinkedIn company name merely looks like this organization's.
export interface LinkedInPerson {
  id: number;
  name: string;
  title: string | null;
  linkedin_url: string | null;
  connected_on: string | null;
  company_raw?: string | null;
  // Set on `linked` people since the list widened from LinkedIn connections to
  // everyone linked to the organization; absent on older servers.
  email?: string | null;
  source?: string | null;
  met_at?: string | null;
  pipeline_stage?: string | null;
  is_linkedin_contact?: boolean;
}

export interface LinkedInConnections {
  linked: LinkedInPerson[];
  possible: LinkedInPerson[];
}

export interface OrganizationDetail extends Organization {
  // How it was created (see gcrm/sources.py); null on rows from before it was recorded.
  source?: string | null;
  phone: string | null;
  notes: string | null;
  decision_maker?: string | null;
  preferred_contact_method?: string | null;
  // Venue notes, as on the web page.
  best_visit_time?: string | null;
  access_notes?: string | null;
  space_notes?: string | null;
  price_sensitivity?: string | null;
  // How far from home, in km; null without coordinates (absent on older servers).
  distance_km?: number | null;
  interactions: Interaction[];
  opportunity_analysis: OpportunityAnalysis | null;
  // Everyone we know at the organization (the key keeps its LinkedIn-era name).
  // Absent on servers that predate the LinkedIn import.
  linkedin_connections?: LinkedInConnections;
  // What the visits so far say, as the web's Log activity card shows; absent on older servers.
  visit_summary?: VisitSummary;
  // One-off sales, newest first; absent on older servers.
  sales?: Sale[];
}

export interface Sale {
  id: number;
  deal_id: number;
  amount_eur: string;
  won_on: string; // YYYY-MM-DD
  description: string | null;
  offer: string; // the offer's name
  /** Only a collected sale is money won; booked and contracted ones are the pipeline. */
  status?: SaleStatus; // older servers send none: collected
  expected_on?: string | null;
  collected_on?: string | null;
  /** a contract paid in monthly payments: this is payment series_part of series_total */
  series_id?: string | null;
  series_part?: number | null;
  series_total?: number | null;
}

/** Delete a one-off sale recorded by mistake. Admin only. */
export async function deleteOrganizationSale(organizationId: number, saleId: number): Promise<void> {
  await client.delete(`/api/contacts/${organizationId}/sales/${saleId}`);
}

export interface VisitSummary {
  last_visited?: string | null; // YYYY-MM-DD
  last_visit_minutes?: number | null;
  first_attitude?: string[] | null;
  last_attitude?: string[] | null;
  last_my_read?: string[] | null;
  materials_left?: string | null;
  followup_promised?: string | null;
}

export interface RecommendedService {
  service: string;
  outcome: string;
  rationale: string;
}

// The explainable AI/software opportunity assessment produced by the
// opportunity agent. Scores are 0–100. Mirrors the web organization-detail render.
export interface OpportunityAnalysis {
  opportunity_score: number | null;
  confidence_score: number | null;
  priority_score: number | null;
  fit_reasoning: string | null;
  suggested_approach: string | null;
  evidence: string[];
  recommended_services: RecommendedService[];
  discovery_questions: string[];
  analysis_date: string | null;
  model_used: string | null;
}

export interface Interaction {
  // Absent on servers that predate meeting notes.
  id?: number;
  interaction_date: string;
  method: string | null;
  direction: string | null;
  summary: string | null;
  outcome: string | null;
  next_action?: string | null;
  next_action_date?: string | null;
  // Absent on servers from before the history carried them.
  duration_minutes?: number | null;
  attitude?: string[] | null;
  my_read?: string[] | null;
  materials_left?: string | null;
  offer?: string | null; // the offer's name
}

export interface AgentRun {
  id: number;
  agent_name: string;
  status: "running" | "completed" | "failed";
  summary: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface CardFields {
  is_card?: boolean;
  confidence?: number | null;
  company?: string | null;
  name?: string | null;
  title?: string | null;
  email?: string | null;
  phone?: string | null;
  mobile?: string | null;
  website?: string | null;
  linkedin_url?: string | null;
  address?: string | null;
  city?: string | null;
  country?: string | null;
  industry?: string | null;
  language?: string | null;
  note?: string | null;
  // Typed by hand on the confirm screen — never extracted from the card.
  met_at?: string | null;
  error?: string;
}

export interface DupSuggestion {
  id: number;
  name: string;
  city: string | null;
  email: string | null;
  phone: string | null;
}

export interface CaptureResult {
  return_to_queue?: boolean;
  capture_id: number;
  is_card: boolean;
  confidence: number | null;
  fields: CardFields;
  dup_suggestion: DupSuggestion | null;
  cost_usd: number;
}

export interface PendingCard {
  dup_suggestion?: DupSuggestion | null;
  kind?: "card" | "document" | "sign";
  place_json?: SignPlace | null;
  id: number;
  captured_at: string;
  status: string;
  extraction_status: string;
  confidence: number | null;
  extracted: (CardFields & SignFields) | null;
  dup_contact_id: number | null;
  contact_id: number | null;
}

export interface SignFields {
  is_sign?: boolean;
  confidence?: number | null;
  business_name?: string | null;
  business_type?: string | null;
  phone?: string | null;
  website?: string | null;
  tagline?: string | null;
  language?: string | null;
  note?: string | null;
  error?: string;
}

// A Google Place resolved from the sign's business name + GPS. The confirm
// screen shows this and lets the user accept or reject it before a organization
// is created — a wrong match otherwise pollutes the CRM (see api_signs.py).
export interface SignPlace {
  name: string;
  place_id: string;
  address: string;
  city: string;
  website: string;
  phone: string;
}

export interface SignCaptureResult {
  return_to_queue?: boolean;
  capture_id: number;
  is_sign: boolean;
  confidence: number | null;
  fields: SignFields;
  place: SignPlace | null;
  dup_suggestion: DupSuggestion | null;
  cost_usd: number;
  // The town sent with the photo, echoed back to pre-fill the confirm screen.
  town?: string;
}

// --- Voice capture ---
export async function processVoice(audioUri: string): Promise<VoiceResult> {
  const form = new FormData();
  form.append("audio", { uri: audioUri, name: "memo.m4a", type: "audio/m4a" } as any);
  const resp = await client.post("/api/voice", form, { timeout: 120000 });
  return resp.data;
}

export async function confirmVoice(body: {
  contact_id?: number | null;
  new_contact_name?: string | null;
  summary: string;
  follow_up_date?: string | null;
  follow_up_text?: string | null;
  follow_up_type?: "commitment" | "check_in" | null;
}): Promise<{ contact_id: number }> {
  const resp = await client.post("/api/voice/confirm", body);
  return resp.data;
}

export interface VoiceCandidate {
  id: number;
  name: string;
  city: string | null;
  email: string | null;
  phone: string | null;
  decision_maker: string | null;
}

export interface VoiceResult {
  transcript: string;
  summary: string;
  contact_query: string | null;
  follow_up_date: string | null;
  follow_up_text: string | null;
  is_new_lead: boolean;
  candidates: VoiceCandidate[];
}

// --- Search (organizations and people in one box) ---
export interface SearchOrganization {
  id: number;
  name: string;
  city: string | null;
  country: string | null;
  type: string | null;
  pipeline_stage: PipelineStage;
  status: OrganizationStatus;
  // Confirmed LinkedIn connections there: "do I know someone?"
  linkedin_connection_count: number;
}

export interface SearchPerson {
  id: number;
  name: string;
  title: string | null;
  city: string | null;
  company: string | null;
  contact_id: number | null;
  is_linkedin_contact: boolean;
  pipeline_stage: PipelineStage | null;
  company_pipeline_stage: PipelineStage | null;
}

export interface SearchResults {
  query: string;
  organizations: SearchOrganization[];
  people: SearchPerson[];
}

export async function searchAll(q: string): Promise<SearchResults> {
  const resp = await client.get("/api/search", { params: { q } });
  return resp.data;
}

// --- People (individuals on scanned cards, linked to their company organization) ---
export const PEOPLE_PAGE_SIZE = 50;
export const ORGANIZATIONS_PAGE_SIZE = 50;

export async function fetchPeople(params: {
  search?: string;
  sort?: PersonSortKey;
  dir?: "asc" | "desc";
  stage?: string; // a pipeline stage, or "none" for people with no stage set
  linkedin?: string; // "1": LinkedIn connections; "unlinked": not yet tied to an organization
  // My rating: "1".."5" exactly, "2+" / "3+" that rating or better (1 is best), "unrated"
  value_rating?: string;
  page?: number; // omit for the whole list
  offer?: string; // an offer's slug: that pipeline only; "all": everyone, each deal in `deals`
} = {}): Promise<Person[]> {
  const resp = await client.get("/api/people", { params });
  return resp.data;
}
export async function fetchPerson(id: number): Promise<Person> {
  const resp = await client.get(`/api/people/${id}`);
  return resp.data;
}

export interface Person {
  /** Its deals for the offer the list asked for, or every offer's. */
  deals?: DealChip[];
  id: number;
  name: string;
  title: string | null;
  email: string | null;
  phone: string | null;
  website: string | null;
  city: string | null;
  country: string | null;
  relationship: string | null;
  notes: string | null;
  met_at: string | null;
  contact_id: number | null;
  company: string | null;
  source: string | null;
  created_at: string;
  is_linkedin_contact?: boolean;
  connected_on?: string | null;
  // Their company as LinkedIn names it, and a different one LinkedIn shows now (a job change to review).
  company_raw?: string | null;
  pending_company_raw?: string | null;
  // How far from home, in km; null without coordinates.
  distance_km?: number | null;
  // "Keep: never delete automatically"; otherwise deleted after retention_days without activity.
  retention_hold?: boolean;
  retention_days?: number;
  // Their LinkedIn profile; absent on servers that predate the LinkedIn import.
  linkedin_url?: string | null;
  // My private rating of them as a contact: 1 (exceptional) .. 5 (minimal); null if unrated.
  value_rating?: number | null;
  // My private short- and long-term value of them: 3 high .. 0 zero; null if unrated.
  short_term_value?: number | null;
  long_term_value?: number | null;
  // The person's own stage tag; null when none is set (and on servers that predate it).
  pipeline_stage?: PipelineStage | null;
  // The stage of the organization they work at, when linked.
  company_pipeline_stage?: PipelineStage | null;
  // What happens next with them, and optionally by when (YYYY-MM-DD). Absent on older servers.
  next_step?: string | null;
  next_step_date?: string | null;
}

export interface PersonInteraction {
  id: number;
  occurred_at: string;
  method: string | null;
  note: string;
  duration_minutes?: number | null;
  attitude?: string[] | null;
  my_read?: string[] | null;
  offer?: string | null; // the offer's name
}

export async function fetchPersonNotes(personId: number): Promise<PersonInteraction[]> {
  const resp = await client.get(`/api/people/${personId}/notes`);
  return resp.data;
}

export async function transcribePersonNote(personId: number, audioUri: string): Promise<{ transcript: string }> {
  const form = new FormData();
  form.append("audio", { uri: audioUri, name: "note.m4a", type: "audio/m4a" } as any);
  const resp = await client.post(`/api/people/${personId}/notes/transcribe`, form, { timeout: 120000 });
  return resp.data;
}

export async function addPersonNote(
  personId: number,
  note: string,
  method: string | null,
  durationMinutes: number | null = null, // how long it took; blank uses the type's default
  offer?: string, // what it was about: an offer's slug or "general"; absent: the server picks
  judgments: { attitude?: string[]; my_read?: string[] } = {}, // how they seemed to feel about me, and to me
): Promise<{ id: number }> {
  const resp = await client.post(`/api/people/${personId}/notes`, {
    note, method, duration_minutes: durationMinutes, ...(offer ? { offer } : {}), ...judgments,
  });
  return resp.data;
}

// --- Meeting notes on an organization (admin only) ---
// in_person is a drop-in (first contact at their place); meeting is a sit-down meeting.
export type MeetingMethod = "in_person" | "meeting" | "phone" | "video" | "email" | "letter" | "linkedin" | "linkedin_reply" | "other";

export async function addOrganizationNote(
  id: number,
  note: {
    note: string;
    method: MeetingMethod | null;
    follow_up_date: string | null; // YYYY-MM-DD
    follow_up_text: string | null;
    follow_up_type?: "commitment" | "check_in" | null;
    duration_minutes?: number | null; // how long it took; blank uses the type's default
    offer?: string; // what it was about: an offer's slug or "general"; absent: the server picks
    attitude?: string[]; // how they seemed to feel about me (services/judgments ATTITUDES)
    my_read?: string[]; // how they seemed to me (services/judgments MY_READS)
    occurred_on?: string | null; // YYYY-MM-DD, today or earlier; absent or null: today
    materials_left?: string | null;
  },
): Promise<{ id: number; follow_up_date: string | null }> {
  const resp = await client.post(`/api/contacts/${id}/notes`, note);
  return resp.data;
}

// Voice to text; nothing is stored until the note is saved.
export async function transcribeOrganizationNote(
  id: number,
  audioUri: string,
): Promise<{ transcript: string }> {
  const form = new FormData();
  form.append("audio", { uri: audioUri, name: "note.m4a", type: "audio/m4a" } as any);
  const resp = await client.post(`/api/contacts/${id}/notes/transcribe`, form, { timeout: 120000 });
  return resp.data;
}

export async function deleteOrganizationNote(id: number, noteId: number): Promise<void> {
  await client.delete(`/api/contacts/${id}/notes/${noteId}`);
}

// Sets (or, with null, clears) the stage tag on a person. Admin only.
// Set or clear my private rating of a person (needs a personal account, not the shared admin).
export async function updatePersonValueRating(personId: number, rating: number | null): Promise<number | null> {
  const resp = await client.put(`/api/people/${personId}/value-rating`, { rating });
  return resp.data.value_rating ?? null;
}

// Link a person to an organization (its id), or unlink them (null). Admin only.
export async function setPersonOrganization(personId: number, contactId: number | null): Promise<void> {
  await client.put(`/api/people/${personId}/organization`, { contact_id: contactId });
}

// Set (or, with a blank step, clear — logged as done) what happens next with a
// person. Every change also lands in their note log on the server.
export async function setPersonNextStep(
  personId: number,
  nextStep: string | null,
  nextStepDate: string | null,
  taskType?: "commitment" | "check_in" | null,
): Promise<{ next_step: string | null; next_step_date: string | null; logged: boolean }> {
  const resp = await client.put(`/api/people/${personId}/next-step`, {
    next_step: nextStep,
    next_step_date: nextStepDate,
    ...(taskType ? { task_type: taskType } : {}),
  });
  return resp.data;
}

// --- Creating and editing records by hand (admin only) ---
// Fields are sent as text; a blank value clears the field on the server. An edit sends
// only the fields that changed, so it can never overwrite a value it did not touch.
export type OrganizationFields = Partial<
  Record<
    | "name" | "type" | "city" | "country" | "website" | "email" | "phone"
    | "decision_maker" | "preferred_contact_method" | "notes"
    | "best_visit_time" | "access_notes" | "space_notes" | "price_sensitivity",
    string
  >
> & {
  do_not_contact?: boolean;
  email_bounced?: boolean;
  research_exhausted?: boolean;
  fit_score?: number | null; // 0..100; null clears it
  pipeline_stage?: PipelineStage;
  offer?: string;
};

export type PersonFields = Partial<
  Record<
    | "name" | "title" | "email" | "phone" | "website" | "city" | "country"
    | "relationship" | "met_at" | "notes" | "linkedin_url",
    string
  >
> & { is_linkedin_contact?: boolean; retention_hold?: boolean };

export async function createOrganization(fields: OrganizationFields): Promise<{ id: number }> {
  const resp = await client.post("/api/contacts", fields);
  return resp.data;
}

export async function editOrganization(id: number, changed: OrganizationFields): Promise<void> {
  await client.patch(`/api/contacts/${id}`, changed);
}

export async function createPerson(
  fields: PersonFields & { contact_id?: number; pipeline_stage?: PipelineStage; offer?: string },
): Promise<{ id: number }> {
  const resp = await client.post("/api/people", fields);
  return resp.data;
}

export async function editPerson(id: number, changed: PersonFields): Promise<void> {
  await client.patch(`/api/people/${id}`, changed);
}

// What the server says when the record being created already exists (HTTP 409).
export interface DuplicateInfo {
  existingId: number | null; // null: nothing to open (deleted, or blocked by a rule)
  name: string | null;
  city: string | null;
}

/** The existing record behind a 409, or null when the error is not a duplicate. */
export function duplicateOf(error: unknown): DuplicateInfo | null {
  const response = (error as any)?.response;
  if (response?.status !== 409) return null;
  const detail = response.data?.detail;
  const object = detail && typeof detail === "object" ? detail : {};
  return {
    existingId: typeof object.existing_id === "number" ? object.existing_id : null,
    name: typeof object.existing_name === "string" ? object.existing_name : null,
    city: typeof object.existing_city === "string" ? object.existing_city : null,
  };
}

// Permanently deletes a person (admin only, no undo).
export async function deletePerson(personId: number): Promise<void> {
  await client.delete(`/api/people/${personId}`);
}

export async function deletePersonNote(personId: number, noteId: number): Promise<void> {
  await client.delete(`/api/people/${personId}/notes/${noteId}`);
}

// --- Reachable fits: the warm-intro work list ---
export interface ReachablePerson {
  id: number;
  name: string;
  title: string | null;
  linkedin_url: string | null;
  connected_on: string | null;
}

export interface ReachableOrganization {
  id: number;
  name: string;
  city: string | null;
  country: string | null;
  type: string | null;
  website: string | null;
  fit_score: number | null;
  people: ReachablePerson[];
}

export const REACHABLE_PAGE_SIZE = 50;

export async function fetchReachable(page: number): Promise<{ total: number; rows: ReachableOrganization[] }> {
  const resp = await client.get("/api/contacts/reachable", { params: { page } });
  return resp.data;
}

// --- Recon (nearby organizations for on-foot field visits) ---
export async function fetchRecon(
  lat: number,
  lng: number,
  notContacted = false,
  limit = 50,
): Promise<ReconContact[]> {
  const resp = await client.get("/api/recon", {
    params: { lat, lng, not_contacted: notContacted, limit },
  });
  return resp.data;
}

export interface ReconContact {
  id: number;
  name: string;
  type: string | null;
  city: string | null;
  latitude: number;
  longitude: number;
  rating: number | null;
  user_ratings: number | null;
  business_status: string | null;
  pipeline_stage: PipelineStage | null;
  status: OrganizationStatus | null;
  do_not_contact: boolean;
  fit_score: number | null;
  phone: string | null;
  website: string | null;
  maps_uri: string | null;
  distance_m: number;
}
