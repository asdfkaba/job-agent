<script setup lang="ts">
// Right side: the posting chosen in the URL, its decision buttons or (view "bewerben") the cover-letter workflow.
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { post, enc, type Ansicht, type Bewertung, type Entscheidung, type Stelle } from "../api";
import { laden, liste } from "../store";
import { cent, istMarkdown, markdown, suche } from "../util";
import Anschreiben from "./Anschreiben.vue";

const route = useRoute();
const router = useRouter();
const ansicht = computed(() => route.params.ansicht as Ansicht);
const id = computed(() => route.params.id as string | undefined);
const aktiv = computed(() => liste.stellen.find(s => s.id === id.value));

const grund = ref("");
const grundFeld = ref<HTMLInputElement>();
const fehler = ref("");
const ergebnis = ref<{ entscheidung: Entscheidung; stelle: Stelle; bewertungen: Bewertung[]; hinweise: string[] } | null>(null);

watch(id, neu => {
  grund.value = ""; fehler.value = "";
  if (neu) ergebnis.value = null; // a new selection replaces the result of the last decision
});
watch(ansicht, () => { ergebnis.value = null; });

async function entscheiden(entscheidung: Entscheidung) {
  const s = aktiv.value!;
  if (entscheidung === "nichts" && !grund.value.trim()) {
    fehler.value = "Bitte einen Grund für die Ablehnung angeben.";
    grundFeld.value?.focus();
    return;
  }
  fehler.value = "";
  try {
    const d = await post<{ bewertungen: Bewertung[]; hinweise: string[] }>(
      `/api/stellen/${enc(s.id)}/entscheidung`, { entscheidung, grund: grund.value });
    ergebnis.value = { entscheidung, stelle: s, ...d };
  } catch (e) {
    fehler.value = `Speichern fehlgeschlagen (${(e as Error).message})`; return;
  }
  await router.push({ name: "stelle", params: { ansicht: ansicht.value } });
  await laden();
}
</script>

<template>
  <p v-if="fehler" class="fehler" role="alert">{{ fehler }}</p>
  <template v-if="ergebnis">
    <h1>Entschieden: {{ ergebnis.entscheidung }}</h1>
    <p class="meta">{{ ergebnis.stelle.titel }} – {{ ergebnis.stelle.firma }}</p>
    <ul v-if="ergebnis.hinweise.length" class="hinweise"><li v-for="h in ergebnis.hinweise" :key="h">{{ h }}</li></ul>
    <h2 style="margin-top:1.5rem">Einschätzungen</h2>
    <p v-if="!ergebnis.bewertungen.length">Noch keine Einschätzung vorhanden.</p>
    <div v-for="(b, i) in ergebnis.bewertungen" :key="i" class="bewertung">
      <strong>{{ b.bewerter }}: {{ b.einschaetzung }}</strong>
      <span class="meta"> · {{ b.datum }}{{ b.gelesen ? '' : ' · nur nach Titel' }}<template v-if="b.usd != null"> · {{ cent(b.usd) }}</template></span>
      <div>{{ b.begruendung }}</div>
    </div>
    <div class="zeile">
      <button @click="ergebnis = null">Weiter</button>
      <button v-if="ergebnis.entscheidung === 'bewerben'" class="primaer"
        @click="router.push({ name: 'stelle', params: { ansicht: 'bewerben', id: ergebnis.stelle.id } })">Zum Anschreiben</button>
    </div>
  </template>
  <template v-else-if="aktiv">
    <p v-if="ansicht === 'aussortiert'" class="meta">Vom Vorfilter aussortiert. Ablehnen bestätigt das, Bewerben/Vormerken holt die Stelle zurück.</p>
    <p v-if="ansicht === 'ohne_grund'" class="meta">Bisher entschieden: <strong>{{ aktiv.entscheidung }}</strong>, ohne Grund. Grund eintragen und dieselbe (oder eine neue) Entscheidung klicken.</p>
    <h1>{{ aktiv.titel }}</h1>
    <p class="meta">
      {{ aktiv.firma }}<span v-if="aktiv.ort"> · {{ aktiv.ort }}</span><span v-if="aktiv.frist"> · Frist {{ aktiv.frist }}</span>
      <span v-if="aktiv.url"> · <a :href="aktiv.url" target="_blank" rel="noopener noreferrer">Anzeige öffnen</a></span>
      <span v-else> · <a :href="suche(aktiv)" target="_blank" rel="noopener noreferrer">Anzeige suchen</a></span>
    </p>
    <div v-if="ansicht === 'bewerben'" id="ablauf-ziel"></div><!-- Anschreiben renders its step bar here -->
    <Anschreiben v-if="ansicht === 'bewerben'" :key="aktiv.id" :stelle="aktiv" />
    <div v-else class="actions">
      <input ref="grundFeld" v-model="grund" placeholder="Grund (Pflicht beim Ablehnen, z. B. „nur Frontend“)" aria-label="Grund">
      <button class="gut" @click="entscheiden('bewerben')">Bewerben</button>
      <button class="mittel" @click="entscheiden('vormerken')">Vormerken</button>
      <button class="schlecht" @click="entscheiden('nichts')">Ablehnen</button>
    </div>
    <div v-if="aktiv.anzeige_text && istMarkdown(aktiv.anzeige_text)" class="text markdown" v-html="markdown(aktiv.anzeige_text)"></div>
    <div v-else-if="aktiv.anzeige_text" class="text">{{ aktiv.anzeige_text }}</div>
    <p v-else-if="aktiv.url">Kein Anzeigentext gespeichert, bitte über „Anzeige öffnen“ lesen.</p>
    <p v-else>Weder Text noch Link gespeichert (Stelle nur aus einer Job-Mail bekannt), bitte über „Anzeige suchen“ finden.</p>
  </template>
  <p v-else-if="id && liste.geladen" class="leer">Diese Stelle ist nicht (mehr) in dieser Ansicht.</p>
  <p v-else-if="!id" class="leer">Links eine Stelle wählen.</p>
</template>
