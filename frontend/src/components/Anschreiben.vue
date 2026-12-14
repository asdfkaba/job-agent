<script lang="ts">
import type { Modell as ModellT } from "../api";
// fetched once per page load, shared by all instances (one per posting)
let modellListe: Promise<{ standard: string; modelle: ModellT[] }> | null = null;
</script>

<script setup lang="ts">
// Cover-letter workflow of one posting (LangGraph run on the server): questions, drafts, PDF, mail, sent.
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import ModellWahl from "./ModellWahl.vue";
import { enc, get, post, type Brief, type Modell, type Stelle, type Zustand } from "../api";
import { laden } from "../store";
import { cent, datum } from "../util";

const props = defineProps<{ stelle: Stelle }>();

const az = ref<Zustand | null>(null);
const laeuft = ref(false);
const laeuftText = ref(""); // what is running: only some actions call a model
const fehler = ref("");
const hinweise = ref<string[]>([]);
const text = ref("");
const modell = ref("");
const modelle = ref<Modell[]>([]);
// The letter as edited in the form; empfaenger and absaetze as plain text.
const bearbeitet = ref<{ empfaenger: string; betreff: string; anrede: string; text: string } | null>(null);
const vorschauUrl = ref<string | null>(null);
const adresse = ref<{ zeilen: string[]; quelle: string; hinweis: string; usd: number } | null>(null);
const adresseLaeuft = ref(false);
const vorschauSeiten = ref(0);
const vorschauLaeuft = ref(false);
const seiten = ref<number | null>(null);
let seitenTimer: ReturnType<typeof setTimeout> | undefined;
let abgebaut = false;

const pfad = computed(() => `/api/anschreiben/${enc(props.stelle.id)}`);
const entwurf = computed(() => az.value!.entwuerfe[az.value!.entwuerfe.length - 1]);
// A letter needs a postal address: at least a line with a German postcode (or a visible [TODO]).
const ohneAdresse = computed(() => !!bearbeitet.value && !/\b\d{5}\b|\[TODO/.test(bearbeitet.value.empfaenger));
const zeichen = computed(() => (bearbeitet.value ? bearbeiteterBrief().absaetze.join(" ").length : 0));
const preis = computed(() => {
  const m = modelle.value.find(m => m.id === modell.value);
  return m ? (m.preis && `${m.preis} pro Mio. Tokens (ein/aus)${m.zdr === false ? " · ohne ZDR: Anbieter darf den Prompt speichern" : ""}`)
           : "Unbekanntes Modell";
});

onMounted(async () => {
  modellListe ??= get("/api/modelle");
  const [d] = await Promise.all([modellListe.catch(() => null), zustandLaden()]);
  if (d) { modelle.value = d.modelle; modell.value = az.value?.modell || d.standard; }
});
onUnmounted(() => {
  abgebaut = true; clearTimeout(seitenTimer);
  if (vorschauUrl.value) URL.revokeObjectURL(vorschauUrl.value);
});

function alsFormular(e: Brief) {
  return { empfaenger: e.empfaenger.join("\n"), betreff: e.betreff, anrede: e.anrede, text: e.absaetze.join("\n\n") };
}

function bearbeiteterBrief(): Brief {
  const b = bearbeitet.value!;
  return { empfaenger: b.empfaenger.split("\n").map(z => z.trim()).filter(Boolean), betreff: b.betreff.trim(),
           anrede: b.anrede.trim(), absaetze: b.text.split(/\n\s*\n/).map(a => a.trim()).filter(Boolean) };
}

watch(az, z => { // fresh editable copy of the latest draft
  if (vorschauUrl.value) { URL.revokeObjectURL(vorschauUrl.value); vorschauUrl.value = null; }
  const e = z?.entwuerfe.length ? z.entwuerfe[z.entwuerfe.length - 1].entwurf : null;
  bearbeitet.value = e && alsFormular(e);
});

watch(bearbeitet, b => { // real page count from a LaTeX build, shortly after the last change
  clearTimeout(seitenTimer); seiten.value = null;
  if (b) seitenTimer = setTimeout(seitenPruefen, 1200);
}, { deep: true });

async function zustandLaden() {
  az.value = await get<Zustand>(pfad.value);
  if (az.value.schritt === "laeuft") setTimeout(() => { if (!abgebaut) zustandLaden(); }, 3000);
}

async function vorschau(brief: Brief) {
  return fetch("/api/vorschau", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(brief) });
}

async function seitenPruefen() {
  const brief = bearbeiteterBrief();
  const r = await vorschau(brief);
  if (r.ok && bearbeitet.value && JSON.stringify(brief) === JSON.stringify(bearbeiteterBrief())) seiten.value = Number(r.headers.get("X-Seiten"));
}

async function vorschauZeigen(brief: Brief = bearbeiteterBrief()) {
  fehler.value = ""; vorschauLaeuft.value = true;
  try {
    const r = await vorschau(brief);
    if (!r.ok) { fehler.value = "Vorschau fehlgeschlagen: " + (await r.json()).detail; return; }
    if (vorschauUrl.value) URL.revokeObjectURL(vorschauUrl.value);
    vorschauSeiten.value = Number(r.headers.get("X-Seiten"));
    vorschauUrl.value = URL.createObjectURL(await r.blob());
    nextTick(() => document.querySelector(".pdf")?.scrollIntoView({ behavior: "smooth" }));
  } finally { vorschauLaeuft.value = false; }
}

async function adresseSuchen() {
  fehler.value = ""; adresseLaeuft.value = true;
  try { adresse.value = await post(`/api/adresse/${enc(props.stelle.id)}`); }
  catch (e) { fehler.value = `Adresssuche fehlgeschlagen: ${(e as Error).message}`; }
  finally { adresseLaeuft.value = false; }
}

function adresseUebernehmen() {
  bearbeitet.value!.empfaenger = adresse.value!.zeilen.join("\n");
  adresse.value = null;
}

function zurueckholen(e: Brief) {
  bearbeitet.value = alsFormular(e);
  nextTick(() => document.querySelector(".brief")?.scrollIntoView({ behavior: "smooth" }));
}

type Aktion = "start" | "antworten" | "ueberarbeiten" | "neu" | "freigeben" | "weiter" | "zurueck";

async function schritt(aktion: Aktion) {
  if ((aktion === "antworten" || aktion === "ueberarbeiten") && !text.value.trim()) {
    fehler.value = "Bitte zuerst etwas eintragen."; return;
  }
  let brief: Brief | null = null;
  if (bearbeitet.value && (aktion === "ueberarbeiten" || aktion === "freigeben")) {
    brief = bearbeiteterBrief();
    if (aktion === "freigeben" && JSON.stringify(brief).includes("[TODO")
        && !confirm("Im Anschreiben steht noch ein [TODO]. Trotzdem freigeben?")) return;
    if (aktion === "freigeben" && ohneAdresse.value
        && !confirm("Beim Empfänger steht keine Postleitzahl, die Adresse fehlt wohl. Trotzdem freigeben?")) return;
  }
  if (aktion === "zurueck" && !confirm("Zurück zum letzten Entwurf? Der Taskz-Task geht zurück nach „Interessant“, "
      + "die Bewerbung gilt als nicht abgeschickt. Nach erneuter Freigabe werden die PDFs neu gebaut und überschrieben.")) return;
  fehler.value = ""; laeuft.value = true;
  laeuftText.value = aktion === "freigeben" ? "LaTeX baut die Bewerbungsmappe …"
    : aktion === "zurueck" ? "Setzt die Bewerbung zurück …" : "Das Modell arbeitet … (10–60 Sekunden)";
  try {
    const d = await post<Zustand>(pfad.value, { aktion, text: text.value, modell: modell.value, entwurf: brief });
    az.value = d; text.value = ""; hinweise.value = d.hinweise || [];
    if (["start", "zurueck"].includes(aktion) || d.schritt === "fertig") await laden(); // refresh the status chips
  } catch (e) {
    fehler.value = `Fehlgeschlagen: ${(e as Error).message}`;
    await zustandLaden();
  } finally { laeuft.value = false; }
}

async function mailSchreiben(aktion: "schreiben" | "freigeben") {
  const z = az.value!;
  fehler.value = ""; laeuft.value = true;
  laeuftText.value = aktion === "freigeben" ? "Speichert die Mail …" : "Das Modell schreibt die Mail …";
  try {
    const bisher = z.mail && { betreff: z.mail.betreff, text: z.mail.text };
    az.value = await post<Zustand>(`/api/mailtext/${enc(props.stelle.id)}`,
      { aktion, an: z.mail?.an || "", modell: modell.value, text: text.value, bisher });
    text.value = "";
  } catch (e) {
    fehler.value = `Fehlgeschlagen: ${(e as Error).message}`;
  } finally { laeuft.value = false; }
}

async function abschicken() {
  if (!confirm("Bewerbung als abgeschickt markieren? Der Taskz-Task wandert nach „Abgeschickt“.")) return;
  fehler.value = ""; laeuft.value = true; laeuftText.value = "Speichert …";
  try {
    const d = await post<{ abgeschickt_am: string; hinweise: string[] }>(`/api/stellen/${enc(props.stelle.id)}/abgeschickt`);
    hinweise.value = d.hinweise;
    await laden(); // the list holds abgeschickt_am
  } catch (e) {
    fehler.value = `Speichern fehlgeschlagen (${(e as Error).message})`;
  } finally { laeuft.value = false; }
}

// Steps as the user sees them; the graph's internal nodes (folder, analysis) belong to "Start".
const SCHRITTE = ["Start", "Fragen", "Entwurf", "Mappe", "Abgeschickt"];
const ablauf = computed(() => {
  const z = az.value;
  if (!z || z.schritt === "laeuft" || (z.schritt === "keiner" && props.stelle.bewerbung_ordner)) return null;
  let aktuell: number;
  if (z.schritt === "fehler") aktuell = !z.analyse ? 0 : !z.entwuerfe.length ? 1 : 2; // the step that raised
  else aktuell = { keiner: 0, fragen: 1, pruefen: 2, fertig: props.stelle.abgeschickt_am ? 5 : 3 }[z.schritt];
  return SCHRITTE.map((name, i) => ({ name, status: i < aktuell ? "erledigt" : i > aktuell ? "offen"
                                      : z.schritt === "fehler" ? "fehler" : "aktuell" }));
});

const mailto = computed(() => {
  const m = az.value?.mail;
  return m ? `mailto:${enc(m.an)}?subject=${enc(m.betreff)}&body=${enc(m.text)}` : "";
});
</script>

<template>
  <Teleport defer to="#ablauf-ziel">
    <ol v-if="ablauf" class="ablauf" aria-label="Ablauf der Bewerbung">
      <li v-for="s in ablauf" :key="s.name" :class="s.status"
          :aria-current="s.status === 'aktuell' || s.status === 'fehler' ? 'step' : undefined">{{ s.name }}</li>
    </ol>
  </Teleport>
  <p v-if="fehler" class="fehler" role="alert">{{ fehler }}</p>
  <div class="anschreiben karte" aria-live="polite">
    <h2>Anschreiben <small v-if="az && az.kosten_usd" class="meta" style="font-weight:400">· bisher {{ cent(az.kosten_usd) }}</small></h2>
    <ul v-if="hinweise.length" class="hinweise"><li v-for="h in hinweise" :key="h">{{ h }}</li></ul>
    <p v-if="laeuft" class="laeuft">{{ laeuftText }}</p>
    <template v-else-if="az">
      <div v-if="!['fertig', 'laeuft'].includes(az.schritt) && !(az.schritt === 'keiner' && stelle.bewerbung_ordner)" class="zeile">
        <label>Modell <ModellWahl v-model="modell" :modelle="modelle" aria-describedby="preis" /></label>
        <small id="preis" class="meta">{{ preis }}</small>
      </div>
      <p v-if="az.schritt === 'keiner' && stelle.bewerbung_ordner">Von Hand angelegt: Ordner <code>{{ stelle.bewerbung_ordner }}</code></p>
      <template v-else-if="az.schritt === 'keiner'">
        <p>Legt den Ordner aus <code>template/</code> an, analysiert die Anzeige und stellt dir Fragen.</p>
        <button class="primaer" @click="schritt('start')">Anschreiben starten</button>
      </template>

      <template v-if="az.schritt === 'fragen' && az.analyse">
        <div class="spalten">
          <div><h3>Anforderungen</h3><ul><li v-for="x in az.analyse.anforderungen" :key="x">{{ x }}</li></ul></div>
          <div><h3>Passt</h3><ul><li v-for="x in az.analyse.passt" :key="x">{{ x }}</li></ul></div>
          <div><h3>Lücken</h3><ul><li v-for="x in az.analyse.luecken" :key="x">{{ x }}</li></ul></div>
        </div>
        <h3>Fragen an dich</h3><ol><li v-for="x in az.analyse.fragen" :key="x">{{ x }}</li></ol>
        <label for="antwort">Deine Antworten</label>
        <textarea id="antwort" v-model="text"></textarea>
        <button class="primaer" @click="schritt('antworten')">Entwurf schreiben</button>
      </template>

      <template v-if="az.schritt === 'pruefen' && bearbeitet">
        <p class="meta">Entwurf {{ az.entwuerfe.length }} von {{ entwurf.modell }}<span v-if="entwurf.usd"> · {{ cent(entwurf.usd) }}</span></p>
        <p v-if="entwurf.entwurf.anmerkung" class="anmerkung"><strong>{{ entwurf.modell }}:</strong> {{ entwurf.entwurf.anmerkung }}</p>
        <div class="brief">
          <label>Empfänger <textarea v-model="bearbeitet.empfaenger" rows="4" :aria-invalid="ohneAdresse"
                                     aria-describedby="adresse"></textarea></label>
          <p v-if="ohneAdresse" id="adresse" class="fehler">Keine Adresse: Straße und PLZ Ort fehlen beim Empfänger.</p>
          <div class="zeile">
            <button :disabled="adresseLaeuft" @click="adresseSuchen"
                    title="Sucht die Postanschrift im Web (Impressum, Kontakt), etwa 0,2 US-Cent">
              {{ adresseLaeuft ? "Sucht die Adresse …" : "Adresse im Web suchen" }}</button>
          </div>
          <div v-if="adresse" class="anmerkung">
            <div class="brieftext-lesen">{{ adresse.zeilen.join("\n") }}</div>
            <p v-if="adresse.hinweis" class="meta">{{ adresse.hinweis }}</p>
            <p class="meta">Quelle: <a :href="adresse.quelle" target="_blank" rel="noopener noreferrer">{{ adresse.quelle }}</a>
              · {{ cent(adresse.usd) }}</p>
            <div class="zeile">
              <button class="gut" @click="adresseUebernehmen">Übernehmen</button>
              <button @click="adresse = null">Verwerfen</button>
            </div>
          </div>
          <label>Betreff <input v-model="bearbeitet.betreff"></label>
          <label>Anrede <input v-model="bearbeitet.anrede"></label>
          <label>Text (Absätze durch Leerzeile getrennt) <textarea v-model="bearbeitet.text" class="brieftext" aria-describedby="zaehler"></textarea></label>
          <p id="zaehler" class="zaehler" :class="{ zuviel: (seiten ?? 0) > 1 }" aria-live="polite">{{ zeichen.toLocaleString("de-DE") }} Zeichen ·
            {{ seiten === null ? "Seitenzahl wird geprüft …" : seiten === 1 ? "passt auf eine Seite ✓" : `${seiten} Seiten – zu lang` }}</p>
        </div>
        <label for="wunsch">Änderungswunsch oder Frage</label>
        <textarea id="wunsch" v-model="text" placeholder="z. B. „zweiten Absatz kürzen, Kubernetes-Projekt erwähnen“ – oder oben direkt im Text ändern"></textarea>
        <div class="zeile">
          <button @click="vorschauZeigen()" :disabled="vorschauLaeuft">{{ vorschauLaeuft ? "Vorschau wird gesetzt …" : "PDF-Vorschau" }}</button>
          <button @click="schritt('ueberarbeiten')">Überarbeiten</button>
          <button @click="schritt('neu')" title="Gewähltes Modell schreibt einen ganz neuen Entwurf, ohne den bisherigen zu sehen">Neu schreiben</button>
          <button class="gut" @click="schritt('freigeben')">Freigeben und PDF bauen</button>
        </div>
      </template>
      <p v-if="az.schritt === 'laeuft'" class="laeuft">Ein Schritt läuft gerade (z. B. in einem anderen Tab) …</p>
      <p v-if="vorschauLaeuft" class="laeuft">LaTeX setzt die Vorschau (ein paar Sekunden) …</p>
      <p v-if="vorschauUrl && vorschauSeiten > 1 && az.schritt === 'pruefen'" class="fehler">
        Das Anschreiben hat {{ vorschauSeiten }} Seiten – kürzen (oder „Überarbeiten“ mit „auf eine Seite kürzen“).</p>
      <iframe v-if="vorschauUrl && az.schritt === 'pruefen'" :src="vorschauUrl + '#view=FitH'" class="pdf" title="PDF-Vorschau des Anschreibens"></iframe>
      <details v-if="az.entwuerfe.length > 1 && az.schritt === 'pruefen'">
        <summary>Frühere Entwürfe ({{ az.entwuerfe.length - 1 }})</summary>
        <div v-for="(e, i) in az.entwuerfe.slice(0, -1)" :key="i" class="frueher">
          <div class="zeile">
            <span class="meta">Entwurf {{ i + 1 }} · {{ e.modell }}<span v-if="e.usd"> · {{ cent(e.usd) }}</span></span>
            <button @click="vorschauZeigen(e.entwurf)" :disabled="vorschauLaeuft">PDF-Vorschau</button>
            <button @click="zurueckholen(e.entwurf)" title="Lädt diesen Entwurf in die Felder oben">Zurückholen</button>
          </div>
          <div class="brieftext-lesen">{{ e.entwurf.anrede }}

{{ e.entwurf.absaetze.join("\n\n") }}</div>
        </div>
      </details>

      <template v-if="az.schritt === 'fehler'">
        <p class="fehler">Der letzte Schritt ist fehlgeschlagen. Deine Eingaben sind gespeichert.</p>
        <button class="primaer" @click="schritt('weiter')">Erneut versuchen</button>
      </template>

      <template v-if="az.schritt === 'fertig'">
        <p>Fertig. Dateien zum Hochladen <span class="meta">(Ordner {{ az.ordner }}/einreichen)</span>:</p>
        <ul v-if="az.dateien.length" class="dateien">
          <li v-for="d in az.dateien.map(p => p.split('/').pop()!)" :key="d">
            <a :href="`${pfad}/datei/${enc(d)}`" target="_blank">{{ d }}</a>
          </li>
        </ul>
        <p v-else><a :href="`${pfad}/pdf`" target="_blank">Bewerbungsmappe öffnen</a></p>
        <p><button :disabled="laeuft" @click="schritt('zurueck')">Zurück zum Entwurf</button></p>
        <details :open="!!az.mail">
          <summary>Mailtext (für Bewerbungen per E-Mail)</summary>
          <template v-if="az.mail">
            <p class="meta">von {{ az.mail.modell }}<span v-if="az.mail.usd"> · {{ cent(az.mail.usd) }}</span></p>
            <label>An <input v-model="az.mail.an" placeholder="keine Adresse in der Anzeige gefunden"></label>
            <label>Betreff <input v-model="az.mail.betreff"></label>
            <label>Text <textarea v-model="az.mail.text" rows="9"></textarea></label>
            <p v-if="az.mail.freigegeben"><span class="chip fertig">freigegeben</span> <span class="meta">gespeichert als {{ az.mail.freigegeben }}</span></p>
            <p><a :href="mailto">Im Mailprogramm öffnen</a> <span class="meta">– Bewerbungsmappe von Hand anhängen</span></p>
          </template>
          <div class="zeile">
            <label>Modell <ModellWahl v-model="modell" :modelle="modelle" /></label>
            <small class="meta">{{ preis }}</small>
          </div>
          <label>{{ az.mail ? "Änderungswunsch" : "Wunsch (optional)" }} <textarea v-model="text" rows="3"
            placeholder="z. B. „Gehaltsvorstellung 55k nennen“ – oder oben direkt im Text ändern"></textarea></label>
          <button :class="{ primaer: !az.mail }" :disabled="laeuft" @click="mailSchreiben('schreiben')">{{ az.mail ? "Überarbeiten" : "Mailtext schreiben" }}</button>
          <button v-if="az.mail" class="gut" :disabled="laeuft" @click="mailSchreiben('freigeben')"
            title="Speichert An, Betreff und Text (mit deinen Änderungen) als mail.md im einreichen-Ordner">Mail freigeben</button>
        </details>
        <iframe :src="`${pfad}/pdf#view=FitH`" class="pdf" title="Bewerbungsmappe"></iframe>
        <p v-if="stelle.abgeschickt_am"><span class="chip fertig">abgeschickt am {{ datum(stelle.abgeschickt_am) }}</span></p>
        <button v-else class="primaer" :disabled="laeuft" @click="abschicken">Abgeschickt</button>
      </template>
    </template>
  </div>
</template>
