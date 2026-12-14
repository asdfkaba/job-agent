// Types of the job-agent API (server.py) and small fetch helpers.

export type Ansicht = "offen" | "bewerben" | "ohne_grund" | "aussortiert";
export type Entscheidung = "bewerben" | "vormerken" | "nichts";

export interface Stelle {
  id: string;
  firma: string;
  titel: string;
  ort: string | null;
  frist: string | null;
  url: string | null;
  anzeige_text: string | null;
  entscheidung?: Entscheidung | null;
  gesehen_am?: string | null; // day of the run that found it (offen, aussortiert)
  nur_titel?: number | null; // pre-filter judged by title only (aussortiert)
  quelle?: string | null;
  bewerbung_ordner?: string | null;
  taskz_id?: number | null;
  abgeschickt_am?: string | null;
  anschreiben?: string; // status of the cover letter (bewerben)
}

export interface Zaehler extends Partial<Record<Ansicht, number>> {
  bewerben_offen?: number;
}

export interface Bewertung {
  bewerter: string;
  einschaetzung: string;
  begruendung: string;
  datum: string;
  gelesen: number;
  usd: number | null; // cost of the rating; null for old ratings and the pre-filter
}

export interface Brief {
  empfaenger: string[];
  betreff: string;
  anrede: string;
  absaetze: string[];
  anmerkung?: string; // the model's note to the user, not part of the letter
}

export interface EntwurfEintrag {
  modell: string;
  usd: number;
  entwurf: Brief;
}

export interface Mail {
  an: string;
  betreff: string;
  text: string;
  modell?: string;
  usd?: number;
  freigegeben?: string;
}

export interface Analyse {
  anforderungen: string[];
  passt: string[];
  luecken: string[];
  fragen: string[];
}

export type Schritt = "keiner" | "fragen" | "pruefen" | "fehler" | "fertig" | "laeuft";

export interface Zustand {
  schritt: Schritt;
  modell: string | null;
  analyse: Analyse | null;
  entwuerfe: EntwurfEintrag[];
  ordner: string | null;
  pdf: string | null;
  dateien: string[];
  mail: Mail | null;
  kosten_usd: number;
  hinweise?: string[];
}

export interface Modell {
  id: string;
  preis: string;
  daten?: "ZDR" | "ZDR/Safety" | "Safety Retention" | "keine Zusage";  // OpenRouter's data policy tier
  hoster?: Record<string, "ZDR" | "Safety Retention">;  // hosters with a commitment; others may serve it too
  offen?: boolean;  // open weights
}

export class ApiFehler extends Error {}

async function antwort<T>(r: Response): Promise<T> {
  if (r.ok) return r.json();
  let detail = `${r.status}`;
  try { detail = (await r.json()).detail ?? detail; } catch { /* no JSON body */ }
  throw new ApiFehler(detail);
}

export async function get<T>(url: string): Promise<T> {
  return antwort<T>(await fetch(url));
}

export async function post<T>(url: string, body?: unknown): Promise<T> {
  return antwort<T>(await fetch(url, {
    method: "POST",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  }));
}

export const enc = encodeURIComponent;
