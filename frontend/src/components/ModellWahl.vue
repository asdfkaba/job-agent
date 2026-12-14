<script setup lang="ts">
// Free-text model field with a themed suggestion list (the native <datalist> popup ignores the page's dark theme).
import { computed, ref, useId } from "vue";
import type { Modell } from "../api";

defineOptions({ inheritAttrs: false });  // aria-describedby etc. belong on the input
const props = defineProps<{ modelle: Modell[] }>();
const wert = defineModel<string>({ required: true });
const id = useId();
const offen = ref(false);
const aktiv = ref(-1);

// Whole list while the field holds a known model (like the datalist), otherwise filtered by what was typed.
const treffer = computed(() => {
  const q = wert.value.trim().toLowerCase();
  if (!q || props.modelle.some(m => m.id === wert.value)) return props.modelle;
  return props.modelle.filter(m => m.id.toLowerCase().includes(q));
});

const gewaehlt = computed(() => props.modelle.find(m => m.id === wert.value));

const DATEN = {
  "ZDR": { klasse: "gut", text: "keine Speicherung nach der Verarbeitung" },
  "ZDR/Safety": { klasse: "gut", text: "je nach Hoster ZDR oder Speicherung nur zur Missbrauchserkennung" },
  "Safety Retention": { klasse: "mittel", text: "Speicherung nur zur Missbrauchserkennung, kein Training" },
  "keine Zusage": { klasse: "schlecht", text: "keine Zusage: Speichern und Training nach Bedingungen des Anbieters möglich" },
} as const;

function hosterText(m: Modell) {
  const h = Object.entries(m.hoster ?? {}).map(([name, s]) => `${name}: ${s}`);
  return `${DATEN[m.daten!].text}${h.length ? `\nHoster mit Zusage: ${h.join(", ")}` : ""}`;
}

function oeffnen() { offen.value = true; aktiv.value = treffer.value.findIndex(m => m.id === wert.value); }
function waehlen(m: Modell) { wert.value = m.id; offen.value = false; }

function taste(e: KeyboardEvent) {
  const n = treffer.value.length;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    if (!offen.value) return oeffnen();
    if (n) aktiv.value = (aktiv.value + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
    document.getElementById(`${id}-${aktiv.value}`)?.scrollIntoView({ block: "nearest" });
  } else if (e.key === "Enter" && offen.value && treffer.value[aktiv.value]) {
    e.preventDefault(); waehlen(treffer.value[aktiv.value]);
  } else if (e.key === "Escape" && offen.value) {
    e.preventDefault(); offen.value = false;
  }
}
</script>

<template>
  <span class="modellwahl">
    <label :for="`${id}-feld`" class="praefix">Modell</label>
    <input :id="`${id}-feld`" v-bind="$attrs" v-model="wert" role="combobox" :aria-describedby="`${id}-info`" autocomplete="off" aria-autocomplete="list" :aria-controls="`${id}-liste`"
           :aria-expanded="offen && treffer.length > 0"
           :aria-activedescendant="offen && aktiv >= 0 ? `${id}-${aktiv}` : undefined"
           @focus="oeffnen" @click="oeffnen" @input="offen = true; aktiv = -1" @blur="offen = false" @keydown="taste">
    <!-- facts of the chosen model inside the field, right-aligned; clicks go through to the input -->
    <span :id="`${id}-info`" class="info">
      <template v-if="gewaehlt">
        <span v-if="gewaehlt.daten" class="label" :class="DATEN[gewaehlt.daten].klasse" :title="hosterText(gewaehlt)">{{ gewaehlt.daten }}</span>
        <span v-if="gewaehlt.offen !== undefined" class="label">{{ gewaehlt.offen ? "offene Gewichte" : "proprietär" }}</span>
        <small v-if="gewaehlt.preis" title="US-Dollar pro Million Tokens, Eingabe / Ausgabe">{{ gewaehlt.preis }}</small>
      </template>
      <small v-else-if="wert && modelle.length">unbekanntes Modell</small>
    </span>
    <ul v-show="offen && treffer.length" :id="`${id}-liste`" role="listbox">
      <!-- mousedown.prevent keeps the focus in the input, so blur does not close the list before the click -->
      <li v-for="(m, i) in treffer" :id="`${id}-${i}`" :key="m.id" role="option" :aria-selected="i === aktiv"
          @mousedown.prevent="waehlen(m)" @mousemove="aktiv = i">
        <span>{{ m.id }}
          <span v-if="m.daten" class="label" :class="DATEN[m.daten].klasse" :title="hosterText(m)">{{ m.daten }}</span>
          <span v-if="m.offen !== undefined" class="label" :title="m.offen ? 'Gewichte veröffentlicht, läuft aber bei einem fremden Hoster' : 'Gewichte nicht veröffentlicht'">{{ m.offen ? "offene Gewichte" : "proprietär" }}</span>
        </span>
        <small v-if="m.preis">{{ m.preis }}</small>
      </li>
    </ul>
  </span>
</template>
