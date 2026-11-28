import { useState, useEffect, useCallback } from "react";
import {
  Alert,
  View,
  Text,
  ScrollView,
  StyleSheet,
  ActivityIndicator,
  Linking,
  TouchableOpacity,
} from "react-native";
import { ContactDateLink } from "../../components/contact-date-link";
import { useLocalSearchParams, useRouter } from "expo-router";
import {
  deleteOrganizationNote,
  fetchOrganization,
  runOpportunityAnalysis,
  updatePersonalPriority,
  updateValueRating,
  OrganizationDetail,
  ValueHorizon,
  VisitSummary,
  OpportunityAnalysis,
  LinkedInConnections,
  LinkedInPerson,
} from "../../services/api";
import { getRole } from "../../services/auth";
import { onChanged, organizationKey } from "../../services/refreshBus";
import {
  SUPPRESSION_FLAGS,
  flagLabelKey,
} from "../../services/organizationState";
import { openWebsite, browsableUrl } from "../../services/webLinks";
import { sourceLabelKey } from "../../services/sourceLabel";
import { useTranslation } from "../../i18n/I18nContext";
import { PersonalPrioritySelector } from "../../components/PersonalPrioritySelector";
import { DealsPanel } from "../../components/DealsPanel";
import { formatDay } from "../../services/dates";
import { NameWithId } from "../../components/NameWithId";
import { ValueRatings } from "../../components/ValueRatings";
import { ActivityEntry } from "../../components/ActivityEntry";
import { SalesCard } from "../../components/SalesCard";
import { LocalRecordDetail } from "../../components/local-record-detail";
import { routeId } from "../../services/route-params";

export default function OrganizationDetailScreen() {
  const { sync_id: syncId } = useLocalSearchParams<{ sync_id?: string }>();
  return syncId ? <LocalRecordDetail kind="organization" syncId={syncId} /> : <OnlineOrganizationDetailScreen />;
}

function OnlineOrganizationDetailScreen() {
  const { t } = useTranslation();
  const { id } = useLocalSearchParams<{ id: string }>();
  const organizationId = routeId(id) ?? 0;
  const [organization, setContact] = useState<OrganizationDetail | null>(null);
  const [loading, setLoading] = useState(organizationId !== 0)  // a malformed link id shows "not found" at once;
  const [loadError, setLoadError] = useState(false);
  const [isAdmin, setIsAdmin] = useState(false);
  const [analysis, setAnalysis] = useState<OpportunityAnalysis | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisError, setAnalysisError] = useState(false);
  const router = useRouter();

  useEffect(() => {
    getRole().then((role) => setIsAdmin(role === "admin"));
  }, []);

  const load = useCallback(
    () =>
      !organizationId ? Promise.resolve() : fetchOrganization(organizationId)
        .then((loaded) => {
          setContact(loaded);
          setAnalysis(loaded.opportunity_analysis);
          setLoadError(false);
        })
        .catch(() => setLoadError(true))
        .finally(() => setLoading(false)),
    [organizationId],
  );

  // Load now, and again whenever a note or stage change was saved elsewhere (the meeting log).
  useEffect(() => {
    load();
    return onChanged(organizationKey(organizationId), () => {
      load();
    });
  }, [organizationId, load]);

  function confirmDeleteNote(noteId: number) {
    Alert.alert(t("meeting.deleteNoteConfirm"), undefined, [
      { text: t("common.cancel"), style: "cancel" },
      {
        text: t("meeting.deleteNote"),
        style: "destructive",
        onPress: () => {
          deleteOrganizationNote(organizationId, noteId)
            .catch(() => undefined)
            .finally(() => {
              load();
            });
        },
      },
    ]);
  }

  async function handleRunAnalysis() {
    setAnalyzing(true);
    setAnalysisError(false);
    try {
      setAnalysis(await runOpportunityAnalysis(organizationId));
    } catch {
      setAnalysisError(true);
    } finally {
      setAnalyzing(false);
    }
  }

  async function handlePrioritySave(priority: number | null) {
    const storedPriority = await updatePersonalPriority(organizationId, priority);
    setContact((current) =>
      current ? { ...current, personal_priority: storedPriority } : current,
    );
  }

  async function handleValueSave(horizon: ValueHorizon, value: number | null) {
    const stored = await updateValueRating("organization", organizationId, horizon, value);
    const field = horizon === "short-term" ? "short_term_value" : "long_term_value";
    setContact((current) => (current ? { ...current, [field]: stored } : current));
  }

  if (loading)
    return (
      <View style={styles.center}>
        <ActivityIndicator color="#7c6fff" />
      </View>
    );
  if (!organization)
    return (
      <View style={styles.center}>
        <Text style={styles.empty}>
          {loadError ? t("organizationDetail.couldntLoad") : t("organizationDetail.notFound")}
        </Text>
      </View>
    );

  const header = [
    [organization.city, organization.country].filter(Boolean).join(", "),
    organization.type,
    organization.distance_km == null ? null : `${Math.round(organization.distance_km)} km`,
  ].filter(Boolean).join(" · ");
  const flags = SUPPRESSION_FLAGS.filter((flag) => organization[flag]);
  const venueNotes = [
    { labelKey: "organizationDetail.bestTimeToVisit", value: organization.best_visit_time },
    { labelKey: "organizationDetail.accessLogistics", value: organization.access_notes },
    { labelKey: "organizationDetail.spaceNotes", value: organization.space_notes },
    { labelKey: "organizationBrief.priceSensitivity", value: organization.price_sensitivity },
    { labelKey: "organizationDetail.generalNotes", value: organization.notes },
  ].filter((note) => !!note.value);

  // The same order as the web's organization page: who and where, who we know there,
  // the ratings and deals, the details, the venue notes, the analysis, then the history.
  return (
    <ScrollView style={styles.container} contentContainerStyle={styles.content}>
      <NameWithId id={organization.id}><Text style={styles.name}>{organization.name}</Text></NameWithId>
      {!!header && <Text style={styles.sub}>{header}</Text>}
      <Text style={styles.sub}>{t("source.addedVia", { source: t(sourceLabelKey(organization.source)) })}</Text>

      {isAdmin && <ContactDateLink kind="organization" id={organization.id} />}
      {isAdmin && (
        <TouchableOpacity
          style={styles.logButton}
          onPress={() =>
            router.push({
              pathname: "/(drawer)/log-meeting",
              params: { kind: "organization", id: String(organization.id), name: organization.name },
            })
          }
          accessibilityRole="button"
        >
          <Text style={styles.logButtonText}>{t("meeting.logButton")}</Text>
        </TouchableOpacity>
      )}

      {isAdmin && (
        <View style={styles.actionRow}>
          <TouchableOpacity
            style={styles.secondaryButton}
            onPress={() =>
              router.push({ pathname: "/(drawer)/edit-organization", params: { id: String(organization.id) } })
            }
            accessibilityRole="button"
          >
            <Text style={styles.secondaryButtonText}>{t("recordForm.edit")}</Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={styles.secondaryButton}
            onPress={() =>
              router.push({
                pathname: "/(drawer)/edit-person",
                params: { companyId: String(organization.id), companyName: organization.name },
              })
            }
            accessibilityRole="button"
          >
            <Text style={styles.secondaryButtonText}>{t("recordForm.addPersonHere")}</Text>
          </TouchableOpacity>
        </View>
      )}

      <LinkedInNotice connections={organization.linkedin_connections} />

      <PersonalPrioritySelector
        key={organization.id}
        priority={organization.personal_priority}
        onSave={handlePrioritySave}
      />
      <ValueRatings
        key={`value-${organization.id}`}
        shortTerm={organization.short_term_value ?? null}
        longTerm={organization.long_term_value ?? null}
        onSave={handleValueSave}
      />

      {/* Stage, status, contact person, next step and money per offer pitched here. */}
      <DealsPanel
        owner="organization"
        ownerId={organization.id}
        canEdit={isAdmin}
        contactPeople={(organization.linkedin_connections?.linked ?? []).map((p) => ({ id: p.id, name: p.name }))}
      />

      <View style={styles.section}>
        <Text style={styles.sectionTitle}>{t("organizationDetail.basicInfo")}</Text>
        {organization.fit_score !== null && (
          <Text style={styles.score}>{t("organizationDetail.score", { score: organization.fit_score })}</Text>
        )}
        {flags.length > 0 && (
          <View style={styles.statusRow}>
            {flags.map((flag) => (
              <Text key={flag} style={styles.flagBadge}>
                {t(flagLabelKey(flag))}
              </Text>
            ))}
          </View>
        )}
        {organization.email && (
          <TouchableOpacity onPress={() => Linking.openURL(`mailto:${organization.email}`)}>
            <Text style={styles.link}>{organization.email}</Text>
          </TouchableOpacity>
        )}
        {organization.phone && (
          <TouchableOpacity onPress={() => Linking.openURL(`tel:${organization.phone}`)}>
            <Text style={styles.link}>{organization.phone}</Text>
          </TouchableOpacity>
        )}
        {organization.website &&
          (browsableUrl(organization.website) ? (
            <TouchableOpacity accessibilityRole="link" onPress={() => openWebsite(organization.website)}>
              <Text style={styles.link}>{organization.website}</Text>
            </TouchableOpacity>
          ) : (
            <Text style={styles.field}>{organization.website}</Text>
          ))}
        {!!organization.preferred_contact_method && (
          <LabelledText label={t("organizationDetail.preferredContact")} value={organization.preferred_contact_method} />
        )}
        {!!organization.decision_maker && (
          <LabelledText label={t("organizationBrief.decisionMaker")} value={organization.decision_maker} />
        )}
      </View>

      {venueNotes.length > 0 && (
        <View style={styles.section}>
          <Text style={styles.sectionTitle}>{t("organizationDetail.venueNotes")}</Text>
          {venueNotes.map((note) => (
            <LabelledText key={note.labelKey} label={t(note.labelKey)} value={note.value as string} />
          ))}
        </View>
      )}

      <OpportunityAnalysisSection
        analysis={analysis}
        isAdmin={isAdmin}
        analyzing={analyzing}
        analysisError={analysisError}
        onRun={handleRunAnalysis}
      />

      <VisitSummaryCard summary={organization.visit_summary} />
      <SalesCard organizationId={organization.id} sales={organization.sales ?? []} canEdit={isAdmin} />

      {organization.interactions.length > 0 && (
        <View style={styles.section}>
          <Text style={styles.sectionTitle}>{t("organizationDetail.history")}</Text>
          {organization.interactions.map((interaction, index) => (
            <ActivityEntry
              key={interaction.id ?? index}
              owner="organization"
              entry={{
                when: formatDay(interaction.interaction_date),
                method: interaction.method,
                durationMinutes: interaction.duration_minutes,
                offer: interaction.offer,
                direction: interaction.direction,
                text: interaction.summary,
                attitude: interaction.attitude,
                myRead: interaction.my_read,
                materialsLeft: interaction.materials_left,
                outcome: interaction.outcome === "note" ? null : interaction.outcome,
                nextAction: interaction.next_action,
                nextActionDate: interaction.next_action_date,
              }}
              onDelete={
                isAdmin && interaction.id !== undefined && interaction.outcome === "note"
                  ? () => confirmDeleteNote(interaction.id as number)
                  : undefined
              }
              deleteLabel={t("meeting.deleteNote")}
            />
          ))}
        </View>
      )}
    </ScrollView>
  );
}

// What the visits so far say, as the web's Log activity card shows: the last visit,
// their first and latest attitude, and my latest read of them. Nothing until logged.
function VisitSummaryCard({ summary }: { summary?: VisitSummary }) {
  const { t } = useTranslation();
  if (!summary) return null;
  const words = (values: string[] | null | undefined, prefix: string) =>
    values?.length ? values.map((v) => t(prefix + v)).join(", ") : null;
  const lines = [
    { labelKey: "organizationBrief.lastVisited", value: summary.last_visited ? formatDay(summary.last_visited) : null },
    { labelKey: "organizationBrief.firstImpression", value: words(summary.first_attitude, "impression.") },
    { labelKey: "organizationBrief.lastImpression", value: words(summary.last_attitude, "impression.") },
    { labelKey: "judgment.lastMyRead", value: words(summary.last_my_read, "myRead.") },
  ].filter((line) => !!line.value);
  if (lines.length === 0) return null;
  return (
    <View style={styles.section}>
      <Text style={styles.sectionTitle}>{t("activity.logTitle")}</Text>
      {lines.map((line) => (
        <LabelledText key={line.labelKey} label={t(line.labelKey)} value={line.value as string} />
      ))}
    </View>
  );
}

// One labelled line of what we know about the organization.
function LabelledText({ label, value }: { label: string; value: string }) {
  return (
    <View style={styles.labelled}>
      <Text style={styles.labelledLabel}>{label}</Text>
      <Text style={styles.fieldText}>{value}</Text>
    </View>
  );
}

// "Who do I know here?" — everyone linked to this organization (business card,
// typed in, LinkedIn), shown at the top so it is the first thing seen when walking
// in cold. Tapping a name opens the person; LinkedIn and email are their own
// buttons. Unconfirmed LinkedIn name-lookalikes sit under their own heading so a
// wrong guess cannot pass for a known contact. Renders nothing when there are none.
function LinkedInNotice({ connections }: { connections?: LinkedInConnections }) {
  const { t } = useTranslation();
  if (!connections || (connections.linked.length === 0 && connections.possible.length === 0)) {
    return null;
  }
  return (
    <View style={styles.linkedinNotice} accessibilityRole="summary">
      {connections.linked.length > 0 && (
        <>
          <Text style={styles.linkedinTitle}>{t("organizationDetail.knownPeople.title")}</Text>
          {connections.linked.map((person) => (
            <KnownPersonRow key={person.id} person={person} />
          ))}
        </>
      )}
      {connections.possible.length > 0 && (
        <>
          <Text style={[styles.linkedinTitle, styles.linkedinPossibleTitle]}>
            {t("organizationDetail.linkedin.possibleTitle")}
          </Text>
          {connections.possible.map((person) => (
            <KnownPersonRow key={person.id} person={person} showCompany />
          ))}
        </>
      )}
    </View>
  );
}

const SOURCE_LABELS = new Set(["card_capture", "manual", "sign_research"]);

function KnownPersonRow({ person, showCompany }: { person: LinkedInPerson; showCompany?: boolean }) {
  const { t } = useTranslation();
  const router = useRouter();
  const label = person.title ? `${person.name} · ${person.title}` : person.name;
  const details = [
    person.pipeline_stage ? t(`stage.${person.pipeline_stage}`) : null,
    person.source && SOURCE_LABELS.has(person.source)
      ? t(`organizationDetail.knownPeople.source.${person.source}`)
      : null,
    person.is_linkedin_contact ? "LinkedIn" : null,
    person.met_at ? t("organizationDetail.knownPeople.metAt", { place: person.met_at }) : null,
  ].filter(Boolean);
  const profile = browsableUrl(person.linkedin_url);
  return (
    <View style={styles.linkedinRow}>
      <TouchableOpacity
        accessibilityRole="link"
        accessibilityLabel={t("organizationDetail.knownPeople.openPerson", { name: person.name })}
        onPress={() => router.push({ pathname: "/(drawer)/person-detail", params: { id: String(person.id) } })}
      >
        <Text style={styles.linkedinLink}>{label}</Text>
      </TouchableOpacity>
      {details.length > 0 && <Text style={styles.linkedinCompany}>{details.join(" · ")}</Text>}
      {showCompany && !!person.company_raw && (
        <Text style={styles.linkedinCompany}>
          {t("organizationDetail.linkedin.companyLabel", { company: person.company_raw })}
        </Text>
      )}
      {(profile || person.email) && (
        <View style={styles.knownPersonActions}>
          {profile && (
            <TouchableOpacity
              accessibilityRole="link"
              accessibilityLabel={t("organizationDetail.linkedin.openProfile", { name: person.name })}
              onPress={() => openWebsite(person.linkedin_url)}
            >
              <Text style={styles.knownPersonAction}>LinkedIn ↗</Text>
            </TouchableOpacity>
          )}
          {!!person.email && (
            <TouchableOpacity
              accessibilityRole="link"
              accessibilityLabel={t("organizationDetail.knownPeople.email", { name: person.name })}
              onPress={() => Linking.openURL(`mailto:${person.email}`)}
            >
              <Text style={styles.knownPersonAction}>✉ {person.email}</Text>
            </TouchableOpacity>
          )}
        </View>
      )}
    </View>
  );
}

// The explainable opportunity assessment: scores, reasoning, recommended
// services, evidence, discovery questions, and the suggested first step —
// display parity with the web organization-detail page. Admins get a button to
// run (or re-run) the analysis; it's synchronous and can take a moment.
function OpportunityAnalysisSection({
  analysis,
  isAdmin,
  analyzing,
  analysisError,
  onRun,
}: {
  analysis: OpportunityAnalysis | null;
  isAdmin: boolean;
  analyzing: boolean;
  analysisError: boolean;
  onRun: () => void;
}) {
  const { t } = useTranslation();

  return (
    <View style={styles.section}>
      <Text style={styles.sectionTitle}>{t("organizationDetail.opportunityAnalysis")}</Text>

      {analysis ? (
        <View style={styles.analysisCard}>
          {analysis.analysis_date && (
            <Text style={styles.analysisDate}>
              {t("organizationDetail.analyzedOn")}{" "}
              {formatDay(analysis.analysis_date)}
            </Text>
          )}
          <View style={styles.scoreGrid}>
            <ScoreChip label={t("organizationDetail.opportunityScore")} value={analysis.opportunity_score} />
            <ScoreChip label={t("organizationDetail.confidenceScore")} value={analysis.confidence_score} />
            <ScoreChip label={t("organizationDetail.outreachPriority")} value={analysis.priority_score} />
          </View>

          {!!analysis.fit_reasoning && (
            <Text style={styles.analysisBody}>{analysis.fit_reasoning}</Text>
          )}

          {analysis.recommended_services.length > 0 && (
            <View style={styles.analysisBlock}>
              <Text style={styles.analysisHeading}>
                {t("organizationDetail.recommendedServices")}
              </Text>
              {analysis.recommended_services.map((service, index) => (
                <View key={index} style={styles.serviceCard}>
                  <Text style={styles.serviceName}>{service.service}</Text>
                  {!!service.outcome && (
                    <Text style={styles.serviceOutcome}>{service.outcome}</Text>
                  )}
                  {!!service.rationale && (
                    <Text style={styles.serviceRationale}>{service.rationale}</Text>
                  )}
                </View>
              ))}
            </View>
          )}

          {analysis.evidence.length > 0 && (
            <BulletBlock title={t("organizationDetail.evidence")} items={analysis.evidence} />
          )}
          {analysis.discovery_questions.length > 0 && (
            <BulletBlock
              title={t("organizationDetail.discoveryQuestions")}
              items={analysis.discovery_questions}
            />
          )}

          {!!analysis.suggested_approach && (
            <View style={styles.analysisBlock}>
              <Text style={styles.analysisHeading}>
                {t("organizationDetail.suggestedApproach")}
              </Text>
              <Text style={styles.analysisBody}>{analysis.suggested_approach}</Text>
            </View>
          )}
        </View>
      ) : (
        <Text style={styles.analysisEmpty}>
          {t("organizationDetail.noOpportunityAnalysis")}
        </Text>
      )}

      {isAdmin && (
        <>
          <Text style={styles.analysisHint}>
            {t("organizationDetail.analyseThisContactHint")}
          </Text>
          <TouchableOpacity
            style={[styles.analyseButton, analyzing && styles.analyseButtonDisabled]}
            onPress={onRun}
            disabled={analyzing}
            accessibilityRole="button"
            accessibilityState={{ disabled: analyzing, busy: analyzing }}
          >
            {analyzing && <ActivityIndicator color="#fff" size="small" />}
            <Text style={styles.analyseButtonText}>
              {analyzing
                ? t("organizationDetail.opportunityAnalysisWorking")
                : analysis
                  ? t("organizationDetail.reRunOpportunityAnalysis")
                  : t("organizationDetail.runOpportunityAnalysis")}
            </Text>
          </TouchableOpacity>
          {analysisError && (
            <Text style={styles.analysisErrorText}>
              {t("organizationDetail.opportunityAnalysisFailed")}
            </Text>
          )}
        </>
      )}
    </View>
  );
}

function ScoreChip({ label, value }: { label: string; value: number | null }) {
  return (
    <View style={styles.scoreChip}>
      <Text style={styles.scoreChipLabel}>{label}</Text>
      <Text style={styles.scoreChipValue}>{value ?? "—"}/100</Text>
    </View>
  );
}

function BulletBlock({ title, items }: { title: string; items: string[] }) {
  return (
    <View style={styles.analysisBlock}>
      <Text style={styles.analysisHeading}>{title}</Text>
      {items.map((item, index) => (
        <View key={index} style={styles.bulletRow}>
          <Text style={styles.bullet}>•</Text>
          <Text style={styles.bulletText}>{item}</Text>
        </View>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  labelled: { marginBottom: 10 },
  labelledLabel: { color: "#888", fontSize: 12, marginBottom: 2 },
  container: { flex: 1, backgroundColor: "#0f0f23" },
  content: { padding: 20 },
  center: {
    flex: 1,
    backgroundColor: "#0f0f23",
    justifyContent: "center",
    alignItems: "center",
  },
  name: { color: "#fff", fontSize: 22, fontWeight: "700", marginBottom: 4 },
  sub: { color: "#888", fontSize: 14, marginBottom: 12 },
  logButton: {
    alignItems: "center",
    backgroundColor: "#7c6fff",
    borderRadius: 10,
    marginTop: 16,
    minHeight: 48,
    justifyContent: "center",
  },
  logButtonText: { color: "#fff", fontSize: 16, fontWeight: "700" },
  actionRow: { flexDirection: "row", gap: 10, marginTop: 10 },
  secondaryButton: {
    alignItems: "center",
    borderColor: "#7c6fff",
    borderRadius: 10,
    borderWidth: 1,
    flex: 1,
    justifyContent: "center",
    minHeight: 46,
    paddingHorizontal: 8,
  },
  secondaryButtonText: { color: "#b9b2ff", fontSize: 14, fontWeight: "600", textAlign: "center" },
  statusRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    marginBottom: 16,
  },
  stageBadge: {
    color: "#0f0f23",
    backgroundColor: "#7c6fff",
    fontSize: 12,
    fontWeight: "700",
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 3,
    overflow: "hidden",
  },
  flagBadge: {
    color: "#ff6b6b",
    borderColor: "#ff6b6b",
    borderWidth: 1,
    fontSize: 12,
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 3,
    overflow: "hidden",
  },
  statusBadge: {
    backgroundColor: "#7c6fff25",
    color: "#7c6fff",
    paddingHorizontal: 12,
    paddingVertical: 4,
    borderRadius: 12,
    fontSize: 12,
    fontWeight: "700",
  },
  score: { color: "#888", fontSize: 13 },
  link: {
    color: "#7c6fff",
    fontSize: 14,
    marginBottom: 8,
    textDecorationLine: "underline",
  },
  field: { color: "#ccc", fontSize: 14, marginBottom: 8 },
  section: { marginTop: 20 },
  sectionTitle: {
    color: "#888",
    fontSize: 11,
    fontWeight: "700",
    letterSpacing: 1,
    marginBottom: 8,
    textTransform: "uppercase",
  },
  fieldText: { color: "#ccc", fontSize: 14, lineHeight: 22 },
  empty: { color: "#555" },

  // --- LinkedIn notice --- (#0a66c2 is LinkedIn's blue, deliberately unlike the app's purple)
  linkedinNotice: {
    backgroundColor: "#0a66c220",
    borderColor: "#0a66c2",
    borderWidth: 1,
    borderRadius: 8,
    padding: 12,
    marginBottom: 16,
  },
  linkedinTitle: { color: "#5aa9f0", fontSize: 13, fontWeight: "700", marginBottom: 6 },
  linkedinPossibleTitle: { color: "#8aa4bd", marginTop: 8 },
  linkedinRow: { marginBottom: 6 },
  linkedinName: { color: "#ddd", fontSize: 14 },
  linkedinLink: { color: "#5aa9f0", fontSize: 14, textDecorationLine: "underline" },
  linkedinCompany: { color: "#888", fontSize: 12, marginTop: 1 },
  knownPersonActions: { flexDirection: "row", flexWrap: "wrap", columnGap: 16, marginTop: 3 },
  knownPersonAction: { color: "#5aa9f0", fontSize: 13, paddingVertical: 4 },

  // --- Opportunity analysis ---
  analysisCard: {
    backgroundColor: "#1a1a2e",
    borderRadius: 10,
    padding: 14,
    borderWidth: 1,
    borderColor: "#7c6fff30",
  },
  analysisDate: { color: "#666", fontSize: 11, marginBottom: 10 },
  scoreGrid: { flexDirection: "row", gap: 8, marginBottom: 12 },
  scoreChip: {
    flex: 1,
    backgroundColor: "#7c6fff15",
    borderRadius: 8,
    paddingVertical: 8,
    paddingHorizontal: 6,
    alignItems: "center",
  },
  scoreChipLabel: {
    color: "#9a90ff",
    fontSize: 10,
    fontWeight: "600",
    marginBottom: 4,
    textAlign: "center",
  },
  scoreChipValue: { color: "#fff", fontSize: 15, fontWeight: "700" },
  analysisBody: { color: "#ccc", fontSize: 14, lineHeight: 21 },
  analysisBlock: { marginTop: 14 },
  analysisHeading: {
    color: "#9a90ff",
    fontSize: 12,
    fontWeight: "700",
    marginBottom: 6,
  },
  serviceCard: {
    backgroundColor: "#0f0f23",
    borderRadius: 8,
    padding: 10,
    marginBottom: 8,
  },
  serviceName: { color: "#fff", fontSize: 14, fontWeight: "700", marginBottom: 2 },
  serviceOutcome: { color: "#ccc", fontSize: 13, lineHeight: 19 },
  serviceRationale: { color: "#888", fontSize: 12, marginTop: 4, lineHeight: 18 },
  bulletRow: { flexDirection: "row", marginBottom: 4, paddingRight: 4 },
  bullet: { color: "#7c6fff", fontSize: 14, marginRight: 8, lineHeight: 20 },
  bulletText: { color: "#ccc", fontSize: 13, lineHeight: 20, flex: 1 },
  analysisEmpty: { color: "#666", fontSize: 13, fontStyle: "italic" },
  analysisHint: { color: "#777", fontSize: 12, lineHeight: 18, marginTop: 14 },
  analyseButton: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
    backgroundColor: "#7c6fff",
    borderRadius: 10,
    paddingVertical: 12,
    paddingHorizontal: 16,
    marginTop: 10,
  },
  analyseButtonDisabled: { backgroundColor: "#4b459a" },
  analyseButtonText: { color: "#fff", fontSize: 14, fontWeight: "700" },
  analysisErrorText: { color: "#ff6b6b", fontSize: 13, marginTop: 8 },
});
