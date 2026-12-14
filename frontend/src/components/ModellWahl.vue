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
    <input v-bind="$attrs" v-model="wert" role="combobox" autocomplete="off" aria-autocomplete="list" :aria-controls="`${id}-liste`"
           :aria-expanded="offen && treffer.length > 0"
           :aria-activedescendant="offen && aktiv >= 0 ? `${id}-${aktiv}` : undefined"
           @focus="oeffnen" @click="oeffnen" @input="offen = true; aktiv = -1" @blur="offen = false" @keydown="taste">
    <ul v-show="offen && treffer.length" :id="`${id}-liste`" role="listbox">
      <!-- mousedown.prevent keeps the focus in the input, so blur does not close the list before the click -->
      <li v-for="(m, i) in treffer" :id="`${id}-${i}`" :key="m.id" role="option" :aria-selected="i === aktiv"
          @mousedown.prevent="waehlen(m)" @mousemove="aktiv = i">
        <span>{{ m.id }}<small v-if="m.zdr === false" class="ohne-zdr"
              title="Kein Zero-Data-Retention-Endpunkt: der Anbieter darf den Prompt speichern">ohne ZDR</small></span>
        <small v-if="m.preis">{{ m.preis }}</small>
      </li>
    </ul>
  </span>
</template>
