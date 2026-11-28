import { useState, useEffect, useCallback } from "react";
import {
  View,
  Text,
  ScrollView,
  StyleSheet,
  ActivityIndicator,
  Alert,
  Linking,
  TouchableOpacity,
} from "react-native";
import { ContactDateLink } from "../../components/contact-date-link";
import { useLocalSearchParams, useRouter } from "expo-router";
import {
  deletePerson,
  fetchPerson,
  Person,
  setPersonOrganization,
  updatePersonValueRating,
  updateValueRating,
  ValueHorizon,
} from "../../services/api";
import { getRole } from "../../services/auth";
import { onChanged, personKey } from "../../services/refreshBus";
import { openWebsite, browsableUrl, linkedinLabel } from "../../services/webLinks";
import { sourceLabelKey } from "../../services/sourceLabel";
import { useTranslation } from "../../i18n/I18nContext";
import { PersonNotesLog } from "../../components/PersonNotesLog";
import { DealsPanel } from "../../components/DealsPanel";
import { PersonalPrioritySelector } from "../../components/PersonalPrioritySelector";
import { NameWithId } from "../../components/NameWithId";
import { formatDay } from "../../services/dates";
import { ValueRatings } from "../../components/ValueRatings";
import { LocalRecordDetail } from "../../components/local-record-detail";
import { routeId } from "../../services/route-params";

export default function PersonDetailScreen() {
  const { sync_id: syncId } = useLocalSearchParams<{ sync_id?: string }>();
  return syncId ? <LocalRecordDetail kind="person" syncId={syncId} /> : <OnlinePersonDetailScreen />;
}

function OnlinePersonDetailScreen() {
  const { t } = useTranslation();
  const { id } = useLocalSearchParams<{ id: string }>();
  const personId = routeId(id) ?? 0;
  const [person, setPerson] = useState<Person | null>(null);
  const [loading, setLoading] = useState(personId !== 0)  // a malformed link id shows "not found" at once;
  const [loadError, setLoadError] = useState(false);
  const router = useRouter();
  const [isAdmin, setIsAdmin] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState(false);

  useEffect(() => {
    getRole().then((role) => setIsAdmin(role === "admin"));
  }, []);

  const load = useCallback(
    () =>
      !personId ? Promise.resolve() : fetchPerson(personId)
        .then((loaded) => {
          setPerson(loaded);
          setLoadError(false);
        })
        .catch(() => setLoadError(true))
        .finally(() => setLoading(false)),
    [personId],
  );

  useEffect(() => {
    load();
    return onChanged(personKey(personId), () => {
      load();
    });
  }, [personId, load]);

  function openOrganization(organizationId: number) {
    router.push({ pathname: "/(drawer)/organization-detail", params: { id: String(organizationId) } });
  }

  function openLinkPicker(current: Person) {
    router.push({
      pathname: "/(drawer)/link-organization",
      params: {
        id: String(current.id),
        name: current.name,
        q: current.company || current.company_raw || "",
        ...(current.contact_id ? { current: String(current.contact_id) } : {}),
      },
    });
  }

  function confirmUnlink(current: Person) {
    Alert.alert(t("personDetail.unlinkConfirm", { company: current.company ?? "" }), undefined, [
      { text: t("common.cancel"), style: "cancel" },
      {
        text: t("personDetail.unlinkOrganization"),
        style: "destructive",
        onPress: () => {
          setPersonOrganization(current.id, null)
            .catch(() => Alert.alert(t("recordForm.saveFailed")))
            .finally(() => {
              load();
            });
        },
      },
    ]);
  }

  function confirmDelete() {
    Alert.alert(t("personDetail.deleteConfirm"), undefined, [
      { text: t("common.cancel"), style: "cancel" },
      {
        text: t("personDetail.delete"),
        style: "destructive",
        onPress: async () => {
          setDeleting(true);
          setDeleteError(false);
          try {
            await deletePerson(personId);
            if (router.canGoBack()) router.back();
            else router.replace("/people");
          } catch {
            setDeleteError(true);
            setDeleting(false);
          }
        },
      },
    ]);
  }

  async function saveRating(rating: number | null) {
    const stored = await updatePersonValueRating(personId, rating);
    setPerson((current) => (current ? { ...current, value_rating: stored } : current));
  }

  async function saveValue(horizon: ValueHorizon, value: number | null) {
    const stored = await updateValueRating("person", personId, horizon, value);
    const field = horizon === "short-term" ? "short_term_value" : "long_term_value";
    setPerson((current) => (current ? { ...current, [field]: stored } : current));
  }

  if (loading)
    return (
      <View style={styles.center}>
        <ActivityIndicator color="#7c6fff" />
      </View>
    );
  if (!person)
    return (
      <View style={styles.center}>
        <Text style={styles.empty}>
          {loadError ? t("personDetail.couldntLoad") : t("personDetail.notFound")}
        </Text>
      </View>
    );

  const place = [person.city, person.country].filter(Boolean).join(", ");
  const distance = person.distance_km == null ? null : `${Math.round(person.distance_km)} km`;

  // The same order as the web's person page: who and where, the ratings and deals,
  // how to reach them, what we know, then the history.
  return (
    <ScrollView style={styles.container} contentContainerStyle={styles.content}>
      <View style={styles.nameRow}>
        <NameWithId id={person.id}><Text style={styles.name}>{person.name}</Text></NameWithId>
        {!!person.is_linkedin_contact && (
          <Text style={styles.linkedinIn} accessibilityLabel={t("linkedin.isConnection")}>in</Text>
        )}
      </View>
      {(!!person.title || !!person.company || !!distance) && (
        <Text style={styles.sub}>
          {person.title}
          {!!person.title && !!person.company && " · "}
          {!!person.company && (person.contact_id ? (
            <Text
              style={styles.inlineLink}
              accessibilityRole="link"
              onPress={() => openOrganization(person.contact_id as number)}
            >
              {person.company}
            </Text>
          ) : person.company)}
          {(!!person.title || !!person.company) && !!distance && " · "}
          {distance}
        </Text>
      )}
      {!!place && <Text style={styles.sub}>{place}</Text>}
      {!!person.pending_company_raw && (
        <Text style={styles.notice}>
          {t("linkedin.jobChanges.notice", { company: person.pending_company_raw })}
        </Text>
      )}

      {isAdmin && <ContactDateLink kind="person" id={person.id} />}
      {isAdmin && (
        <TouchableOpacity
          style={styles.logButton}
          onPress={() =>
            router.push({
              pathname: "/(drawer)/log-meeting",
              params: { kind: "person", id: String(person.id), name: person.name },
            })
          }
          accessibilityRole="button"
        >
          <Text style={styles.logButtonText}>{t("meeting.logButton")}</Text>
        </TouchableOpacity>
      )}
      {isAdmin && (
        <TouchableOpacity
          style={styles.secondaryButton}
          onPress={() => router.push({ pathname: "/(drawer)/edit-person", params: { id: String(person.id) } })}
          accessibilityRole="button"
        >
          <Text style={styles.secondaryButtonText}>{t("recordForm.edit")}</Text>
        </TouchableOpacity>
      )}

      <PersonalPrioritySelector
        key={`rating-${person.id}`}
        kind="person"
        priority={person.value_rating ?? null}
        onSave={saveRating}
      />
      <ValueRatings
        key={`value-${person.id}`}
        shortTerm={person.short_term_value ?? null}
        longTerm={person.long_term_value ?? null}
        onSave={saveValue}
      />

      {/* Stage, status, next step and money per offer pitched to this person. */}
      <DealsPanel owner="person" ownerId={person.id} canEdit={isAdmin} />

      <View style={styles.section}>
        <Text style={styles.sectionTitle}>{t("personDetail.details")}</Text>
        {person.email && (
          <TouchableOpacity onPress={() => Linking.openURL(`mailto:${person.email}`)}>
            <Text style={styles.link}>{person.email}</Text>
          </TouchableOpacity>
        )}
        {person.phone && (
          <TouchableOpacity onPress={() => Linking.openURL(`tel:${person.phone}`)}>
            <Text style={styles.link}>{person.phone}</Text>
          </TouchableOpacity>
        )}
        {person.website &&
          (browsableUrl(person.website) ? (
            <TouchableOpacity accessibilityRole="link" onPress={() => openWebsite(person.website)}>
              <Text style={styles.link}>{person.website}</Text>
            </TouchableOpacity>
          ) : (
            <Text style={styles.fieldText}>{person.website}</Text>
          ))}
        {!!linkedinLabel(person.linkedin_url) && (
          <TouchableOpacity
            style={styles.linkedinButton}
            accessibilityRole="link"
            accessibilityLabel={t("people.openLinkedin", { name: person.name })}
            onPress={() => openWebsite(person.linkedin_url)}
          >
            <Text style={styles.linkedinIn}>in</Text>
            <Text style={styles.linkedinText} numberOfLines={1}>
              {linkedinLabel(person.linkedin_url)} ↗
            </Text>
          </TouchableOpacity>
        )}
        <TouchableOpacity accessibilityRole="button" style={styles.secondaryButton}
          onPress={() => router.push({ pathname: "/(drawer)/saved-messages", params: { id: String(person.id) } })}>
          <Text style={styles.link}>{t("savedMessages.button")}</Text>
        </TouchableOpacity>
      </View>

      <View style={styles.section}>
        <Text style={styles.sectionTitle}>{t("personDetail.context")}</Text>
        {!!person.met_at && <Field label={t("personDetail.metAt")} value={person.met_at} />}
        {!!person.notes && <Field label={t("common.notes")} value={person.notes} />}
        <Field label={t("personDetail.company")}>
          {person.company && person.contact_id ? (
            <Text
              style={styles.inlineLink}
              accessibilityRole="link"
              onPress={() => openOrganization(person.contact_id as number)}
            >
              {person.company}
            </Text>
          ) : (
            <Text style={styles.fieldText}>{person.company || "—"}</Text>
          )}
          {isAdmin && (
            <View style={styles.linkActions}>
              <TouchableOpacity onPress={() => openLinkPicker(person)} accessibilityRole="button">
                <Text style={styles.inlineLink}>{t("personDetail.linkOrganization")}</Text>
              </TouchableOpacity>
              {!!person.contact_id && (
                <TouchableOpacity onPress={() => confirmUnlink(person)} accessibilityRole="button">
                  <Text style={styles.unlink}>{t("personDetail.unlinkOrganization")}</Text>
                </TouchableOpacity>
              )}
            </View>
          )}
        </Field>
        {!!person.is_linkedin_contact && (
          <>
            <Field label={t("linkedin.connectedOn")} value={formatDay(person.connected_on) || "—"} />
            <Field
              label={t("linkedin.companyOnLinkedin")}
              value={
                person.company_raw
                  ? person.contact_id
                    ? person.company_raw
                    : `${person.company_raw} (${t("linkedin.notLinked")})`
                  : "—"
              }
            />
          </>
        )}
        <Field label={t("personDetail.source")} value={t(sourceLabelKey(person.source))} />
        <Field label={t("common.added")} value={formatDay(person.created_at) || "—"} />
      </View>

      <PersonNotesLog personId={person.id} />

      {isAdmin && (
        <View style={styles.section}>
          <TouchableOpacity
            style={[styles.deleteButton, deleting && styles.deleteButtonDisabled]}
            onPress={confirmDelete}
            disabled={deleting}
            accessibilityRole="button"
            accessibilityState={{ disabled: deleting, busy: deleting }}
          >
            <Text style={styles.deleteButtonText}>{t("personDetail.delete")}</Text>
          </TouchableOpacity>
          {deleteError && <Text style={styles.deleteError}>{t("personDetail.deleteFailed")}</Text>}
        </View>
      )}
    </ScrollView>
  );
}

// One labelled line of what we know about them.
function Field({ label, value, children }: { label: string; value?: string; children?: React.ReactNode }) {
  return (
    <View style={styles.field}>
      <Text style={styles.fieldLabel}>{label}</Text>
      {children ?? <Text style={styles.fieldText}>{value}</Text>}
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0f0f23" },
  content: { padding: 20 },
  center: {
    flex: 1,
    backgroundColor: "#0f0f23",
    justifyContent: "center",
    alignItems: "center",
  },
  name: { color: "#fff", fontSize: 22, fontWeight: "700", marginBottom: 4 },
  nameRow: { alignItems: "center", flexDirection: "row", flexWrap: "wrap", gap: 8 },
  sub: { color: "#888", fontSize: 14, marginBottom: 8 },
  inlineLink: { color: "#7c6fff", textDecorationLine: "underline" },
  linkActions: { flexDirection: "row", gap: 18, marginTop: 6 },
  unlink: { color: "#ff6b6b" },
  notice: {
    backgroundColor: "#2a2440",
    borderRadius: 8,
    color: "#d8d3ff",
    fontSize: 13,
    marginBottom: 8,
    padding: 10,
  },
  field: { marginBottom: 10 },
  fieldLabel: { color: "#888", fontSize: 12, marginBottom: 2 },
  link: {
    color: "#7c6fff",
    fontSize: 14,
    marginBottom: 8,
    textDecorationLine: "underline",
  },
  linkedinButton: {
    alignItems: "center",
    alignSelf: "flex-start",
    borderColor: "#0a66c2",
    borderRadius: 8,
    borderWidth: 1,
    flexDirection: "row",
    gap: 8,
    marginBottom: 8,
    marginTop: 2,
    maxWidth: "100%",
    minHeight: 44,
    paddingHorizontal: 12,
  },
  linkedinIn: {
    backgroundColor: "#0a66c2",
    borderRadius: 3,
    color: "#fff",
    fontSize: 12,
    fontWeight: "800",
    overflow: "hidden",
    paddingHorizontal: 5,
    paddingVertical: 1,
  },
  linkedinText: { color: "#5aa9f0", flexShrink: 1, fontSize: 14 },
  logButton: {
    alignItems: "center",
    backgroundColor: "#7c6fff",
    borderRadius: 10,
    marginTop: 16,
    minHeight: 48,
    justifyContent: "center",
  },
  logButtonText: { color: "#fff", fontSize: 16, fontWeight: "700" },
  secondaryButton: {
    alignItems: "center",
    borderColor: "#7c6fff",
    borderRadius: 10,
    borderWidth: 1,
    justifyContent: "center",
    marginTop: 10,
    minHeight: 46,
  },
  secondaryButtonText: { color: "#b9b2ff", fontSize: 14, fontWeight: "600" },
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
  deleteButton: {
    borderColor: "#ff6b6b",
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 12,
    alignItems: "center",
  },
  deleteButtonDisabled: { opacity: 0.5 },
  deleteButtonText: { color: "#ff6b6b", fontSize: 14, fontWeight: "700" },
  deleteError: { color: "#ff6b6b", fontSize: 13, marginTop: 8 },
});
