// State shared by the sidebar and the detail view: the list of the current view and the counters.
import { reactive } from "vue";
import { get, type Ansicht, type Stelle, type Zaehler } from "./api";

export const liste = reactive({ ansicht: "offen" as Ansicht, stellen: [] as Stelle[], zaehler: {} as Zaehler,
                                geladen: false });

export async function laden(ansicht: Ansicht = liste.ansicht) {
  get<Zaehler>("/api/zaehler").then(z => { liste.zaehler = z; });
  const stellen = await get<Stelle[]>(`/api/offen?ansicht=${ansicht}`);
  if (ansicht !== liste.ansicht) return; // the user switched views meanwhile
  liste.stellen = stellen;
  liste.geladen = true;
}
