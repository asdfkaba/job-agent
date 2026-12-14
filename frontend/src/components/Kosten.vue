<script setup lang="ts">
// Recorded LLM costs: cover letters (per application, per model) and agent ratings (per rater).
import { computed, onMounted, ref } from "vue";
import { get } from "../api";
import { cent } from "../util";

interface Kosten {
  bewerbungen: { id: string; firma: string; titel: string; aufrufe: number; usd: number }[];
  modelle: { modell: string; aufrufe: number; usd: number }[];
  bewerter: { bewerter: string; anzahl: number; mit_kosten: number; usd: number }[];
}

const k = ref<Kosten | null>(null);
const fehler = ref("");
onMounted(async () => {
  try { k.value = await get<Kosten>("/api/kosten"); } catch (e) { fehler.value = (e as Error).message; }
});

const summe = (xs: { usd: number }[]) => xs.reduce((s, x) => s + x.usd, 0);
const anschreiben = computed(() => (k.value ? summe(k.value.bewerbungen) : 0));
const bewertungen = computed(() => (k.value ? summe(k.value.bewerter) : 0));
const dollar = (usd: number) => usd.toLocaleString("de-DE", { style: "currency", currency: "USD" });
</script>

<template>
  <h1>Kosten</h1>
  <p class="meta">Was die LLM-API pro Aufruf gemeldet hat. Bewertungen erst seit 14.12. erfasst; Embeddings und frühere
    Läufe fehlen, die vollständige Summe zeigt das OpenRouter-Dashboard.</p>
  <p v-if="fehler" class="fehler" role="alert">{{ fehler }}</p>
  <template v-if="k">
    <div class="kacheln">
      <div class="karte"><div class="meta">Gesamt erfasst</div><div class="betrag">{{ dollar(anschreiben + bewertungen) }}</div></div>
      <div class="karte"><div class="meta">Anschreiben &amp; Mails</div><div class="betrag">{{ dollar(anschreiben) }}</div></div>
      <div class="karte"><div class="meta">Agenten-Bewertungen</div><div class="betrag">{{ dollar(bewertungen) }}</div></div>
    </div>

    <div class="karte">
      <h2>Bewerbungen</h2>
      <p v-if="!k.bewerbungen.length" class="meta">Noch keine.</p>
      <table v-else>
        <thead><tr><th>Stelle</th><th class="zahl">Aufrufe</th><th class="zahl">Kosten</th></tr></thead>
        <tbody>
          <tr v-for="b in k.bewerbungen" :key="b.id">
            <td><RouterLink :to="{ name: 'stelle', params: { ansicht: 'bewerben', id: b.id } }">{{ b.firma }}</RouterLink>
              <span class="meta"> – {{ b.titel }}</span></td>
            <td class="zahl">{{ b.aufrufe }}</td><td class="zahl">{{ cent(b.usd) }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="karte">
      <h2>Anschreiben nach Modell</h2>
      <table v-if="k.modelle.length">
        <thead><tr><th>Modell</th><th class="zahl">Aufrufe</th><th class="zahl">Kosten</th></tr></thead>
        <tbody>
          <tr v-for="m in k.modelle" :key="m.modell"><td>{{ m.modell }}</td><td class="zahl">{{ m.aufrufe }}</td><td class="zahl">{{ cent(m.usd) }}</td></tr>
        </tbody>
      </table>
    </div>

    <div class="karte">
      <h2>Agenten-Bewertungen nach Bewerter</h2>
      <p v-if="!k.bewerter.length" class="meta">Noch keine Bewertung mit Kostenangabe (ab dem nächsten Lauf von agent.py / agent_lc.py).</p>
      <table v-else>
        <thead><tr><th>Bewerter</th><th class="zahl">Bewertungen</th><th class="zahl">Kosten</th><th class="zahl">pro Stelle</th></tr></thead>
        <tbody>
          <tr v-for="b in k.bewerter" :key="b.bewerter">
            <td>{{ b.bewerter }}</td>
            <td class="zahl">{{ b.mit_kosten }}<span v-if="b.anzahl > b.mit_kosten" class="meta"> (+{{ b.anzahl - b.mit_kosten }} ohne Angabe)</span></td>
            <td class="zahl">{{ cent(b.usd) }}</td><td class="zahl">{{ cent(b.usd / b.mit_kosten) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </template>
</template>

<style scoped>
.kacheln { display: grid; grid-template-columns: repeat(auto-fit, minmax(13rem, 1fr)); gap: 1rem; }
.kacheln .karte { margin: 1rem 0 0; }
.betrag { font-size: 1.6rem; font-weight: 700; font-variant-numeric: tabular-nums; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-size: .8rem; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }
th, td { padding: .45rem .5rem; border-bottom: 1px solid var(--line); }
.zahl { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
</style>
