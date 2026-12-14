<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { get, post, type Ansicht, type Stelle, type Zaehler } from "./api";
import { laden, liste } from "./store";
import { datum } from "./util";

const route = useRoute();
const router = useRouter();

const ANSICHTEN: [Ansicht, string, string][] = [
  ["offen", "Offen", "Noch nicht entschiedene Stellen"],
  ["bewerben", "Bewerben", "Anschreiben und Abschicken"],
  ["ohne_grund", "Ohne Grund", "Abgelehnt, aber ohne Grund"],
  ["aussortiert", "Aussortiert", "Stichprobe des Vorfilters"],
];

const ansicht = computed(() => route.params.ansicht as Ansicht | undefined);
const aktivId = computed(() => route.params.id as string | undefined);

watch(ansicht, a => {
  if (!a) { get<Zaehler>("/api/zaehler").then(z => { liste.zaehler = z; }); return; } // e.g. /kosten: counts only
  liste.ansicht = a; liste.stellen = []; liste.geladen = false;
  laden(a);
}, { immediate: true });

function oeffnen(s: Stelle) {
  router.push({ name: "stelle", params: { ansicht: liste.ansicht, id: s.id } });
}

function neuerLauf(i: number) {
  const s = liste.stellen[i];
  return !!s.gesehen_am && (i === 0 || liste.stellen[i - 1].gesehen_am !== s.gesehen_am);
}

async function laufAbschliessen(tag: string) {
  const n = liste.stellen.filter(x => x.gesehen_am === tag).length;
  if (!confirm(`Alle ${n} Stellen vom ${datum(tag)} als abgelehnt bestätigen? Vorher zurückgeholte Stellen sind nicht betroffen.`)) return;
  try {
    await post("/api/aussortiert/abschliessen", { gesehen_am: tag });
  } catch (e) {
    alert(`Abschließen fehlgeschlagen (${(e as Error).message})`); return;
  }
  if (liste.stellen.find(x => x.id === aktivId.value)?.gesehen_am === tag) router.push({ name: "stelle", params: { ansicht: "aussortiert" } });
  await laden();
}

// Settings menu next to the title; closes on any click outside it.
const einstellungen = ref(false);
const einstellungenEl = ref<HTMLElement>();
const schliessen = (e: MouseEvent) => {
  if (!einstellungenEl.value?.contains(e.target as Node)) einstellungen.value = false;
};
onMounted(() => document.addEventListener("click", schliessen));
onUnmounted(() => document.removeEventListener("click", schliessen));
watch(() => route.fullPath, () => { einstellungen.value = false; });

const ANSCHREIBEN_CHIP: Record<string, string> = { "fertig": "fertig", "in Arbeit": "arbeit", "von Hand angelegt": "fertig" };
</script>

<template>
  <main>
    <nav aria-label="Stellen">
      <div class="kopf">
        <div class="logo">Job<span>·</span>Agent</div>
        <div ref="einstellungenEl" class="einstellungen">
          <button class="zahnrad" :aria-expanded="einstellungen" aria-haspopup="menu" aria-label="Einstellungen"
                  title="Einstellungen" @click="einstellungen = !einstellungen">
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"
                 stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
          </button>
          <ul v-if="einstellungen" class="einstellungen-menue" role="menu">
            <li role="none"><RouterLink role="menuitem" :to="{ name: 'kosten' }">Kosten</RouterLink></li>
          </ul>
        </div>
      </div>
      <ul class="menue" aria-label="Ansicht">
        <li v-for="[wert, name, hilfe] in ANSICHTEN" :key="wert">
          <button :aria-current="ansicht === wert" :title="hilfe" @click="router.push({ name: 'stelle', params: { ansicht: wert } })">
            <span>{{ name }}</span>
            <span v-if="wert === 'bewerben' && liste.zaehler.bewerben_offen" class="marker"
                  :title="`${liste.zaehler.bewerben_offen} noch nicht abgeschickt`">{{ liste.zaehler.bewerben_offen }} in Arbeit</span>
            <span class="anzahl">{{ liste.zaehler[wert] ?? "" }}</span>
          </button>
        </li>
      </ul>
      <div v-if="ansicht" class="liste">
        <p v-if="liste.geladen && !liste.stellen.length">Keine Stellen in dieser Ansicht.</p>
        <template v-for="(s, i) in liste.stellen" :key="s.id">
          <h3 v-if="neuerLauf(i)" class="lauf">
            <span>Lauf vom {{ datum(s.gesehen_am!) }} · {{ liste.stellen.filter(x => x.gesehen_am === s.gesehen_am).length }}</span>
            <button v-if="ansicht === 'aussortiert'" @click.stop="laufAbschliessen(s.gesehen_am!)"
              title="Alle verbleibenden Stellen dieses Laufs als abgelehnt bestätigen (Grund: der des Vorfilters)">Lauf abschließen</button>
          </h3>
          <button @click="oeffnen(s)" :aria-current="aktivId === s.id">
            {{ s.titel }}<small>{{ [s.firma, s.ort].filter(Boolean).join(" · ") }}</small>
            <span v-if="ansicht === 'aussortiert' && s.nur_titel" class="chip offen" title="Der Vorfilter hat die Anzeige nicht gelesen, nur den Titel">nur Titel</span>
            <span v-if="s.entscheidung && ansicht !== 'bewerben'" class="chip" :class="s.entscheidung">{{ s.entscheidung }}</span>
            <span v-if="s.quelle === 'vermittlungsvorschlag'" class="chip arbeit" title="Vermittlungsvorschlag der BA: Bewerbung ist Pflicht">VV</span>
            <span v-if="ansicht === 'bewerben' && s.abgeschickt_am" class="chip fertig">abgeschickt {{ datum(s.abgeschickt_am) }}</span>
            <span v-else-if="ansicht === 'bewerben'" class="chip" :class="ANSCHREIBEN_CHIP[s.anschreiben ?? ''] || 'offen'">{{ s.anschreiben }}</span>
          </button>
        </template>
      </div>
    </nav>
    <section><div class="inhalt"><RouterView /></div></section>
  </main>
</template>
