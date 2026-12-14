import DOMPurify from "dompurify";
import { marked } from "marked";

export function datum(iso: string) {
  return new Date(iso).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" });
}

export function cent(usd: number) {
  return `${(usd * 100).toLocaleString("de-DE", { maximumFractionDigits: 2 })} US-Cent`;
}

// BA postings are Markdown; others are plain or pdftotext layout, where Markdown would turn indents into code blocks.
export function istMarkdown(t: string) {
  return /^#{1,6} |\*\*\S|^\s*[-*] \S/m.test(t);
}

export function markdown(t: string) { // posting text comes from the web: sanitize, links open in a new tab
  const html = DOMPurify.sanitize(marked.parse(t, { breaks: true, async: false }));
  return html.replaceAll("<a ", '<a target="_blank" rel="noopener noreferrer" ');
}

export function suche(s: { firma: string; titel: string }) { // postings known only from a job mail
  return "https://www.google.com/search?q=" + encodeURIComponent(`"${s.firma}" ${s.titel} Stellenanzeige`);
}
