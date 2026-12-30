// Bezpieczny podgląd Markdown: tekst dokumentu trafia do DOM wyłącznie jako węzły tekstowe.
// Tworzone są tylko elementy o nazwach wpisanych tutaj na stałe, bez żadnych atrybutów.
// Nie ma odnośników, obrazów ani surowego HTML — znaczniki z dokumentu widać jako tekst.

const FENCE = /^\s*(```|~~~)/;
const HEADING = /^(#{1,6})\s(.*)$/s; // tytuł porządkuje headingTitle — bez nawrotów w wyrażeniu
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^\s*>\s?/;
const ITEM = /^\s*(?:[-*+]|(\d+)[.)])\s+(.*)$/;
const TABLE_RULE_CELL = /^:?-+:?$/;
// `kod`, ![obraz](adres), [odnośnik](adres), **gruby**, *pochylony*
// Adres w nawiasie (także z jedną parą nawiasów w środku) jest pomijany w całości.
const TARGET = String.raw`\((?:[^()]|\([^()]*\))*\)`;
const INLINE = new RegExp(
  "`([^`]+)`" +
    String.raw`|!\[([^\]]*)\]${TARGET}|\[([^\]]*)\]${TARGET}` +
    String.raw`|\*\*(\S(?:.*?\S)?)\*\*|\*(\S(?:.*?\S)?)\*`,
  "g",
);
const INLINE_LIMIT = 20000; // dłuższy akapit zostaje zwykłym tekstem (czas dopasowania)
const QUOTE_DEPTH = 8;

function element(doc, tag, text) {
  const node = doc.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function inline(doc, parent, text) {
  if (text.length > INLINE_LIMIT) {
    parent.appendChild(doc.createTextNode(text));
    return parent;
  }
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    const [whole, code, image, link, strong, em] = match;
    if (match.index > last) parent.appendChild(doc.createTextNode(text.slice(last, match.index)));
    if (code !== undefined) parent.appendChild(element(doc, "code", code));
    else if (image !== undefined) parent.appendChild(doc.createTextNode(`[obraz: ${image}]`));
    else if (link !== undefined) inline(doc, parent, link);
    else if (strong !== undefined) parent.appendChild(inline(doc, element(doc, "strong"), strong));
    else parent.appendChild(inline(doc, element(doc, "em"), em));
    last = match.index + whole.length;
  }
  if (last < text.length) parent.appendChild(doc.createTextNode(text.slice(last)));
  return parent;
}

// Komórki wiersza tabeli, w jednym przejściu po znakach. Kreska po nieparzystej liczbie
// backslashy („\|”) jest treścią komórki i znika tylko ten jeden backslash; po parzystej
// („\\|”) dzieli wiersz. Pozostałe backslashe zostają bez zmian. Kreska w domkniętym kodzie
// `…` (jak w INLINE: niepustym) nie dzieli wiersza; niedomknięty backtick to zwykły znak.
// Zewnętrzne kreski są opcjonalne.
function cells(line) {
  const text = line.trim();
  const out = [];
  let cell = "";
  let codeEnd = -1; // pozycja backticka zamykającego bieżący kod
  for (let i = text.startsWith("|") ? 1 : 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === "\\") {
      let end = i + 1; // koniec ciągu backslashy
      while (text[end] === "\\") end += 1;
      const escaped = text[end] === "|" && (end - i) % 2 === 1;
      cell += escaped ? `${text.slice(i, end - 1)}|` : text.slice(i, end);
      i = escaped ? end : end - 1;
    } else if (char === "|" && i > codeEnd) {
      out.push(cell.trim());
      cell = "";
    } else {
      if (char === "`" && i > codeEnd) {
        // -1: dalej nie ma backticka, więc ta gałąź już się nie powtórzy
        const end = text.indexOf("`", i + 1);
        if (end > i + 1) codeEnd = end;
      }
      cell += char;
    }
  }
  if (cell || !out.length) out.push(cell.trim()); // po ostatniej kresce nie ma pustej komórki
  return out;
}

// Nagłówek tabeli i jej separator: obie linie mają kreskę „|”, separator składa się z samych
// komórek z myślników i ma tyle komórek co nagłówek (liczonych przez cells, więc z ucieczkami).
// Samo „---” pod linią „A | B” to linia pozioma, nie separator.
function startsTable(header, rule) {
  if (!header.includes("|") || !rule.includes("|")) return false;
  const ruleCells = cells(rule);
  return (
    ruleCells.every((cell) => TABLE_RULE_CELL.test(cell)) && ruleCells.length === cells(header).length
  );
}

// Tytuł bez zamykających znaków # — tylko gdy poprzedza je odstęp („C#” zostaje w całości).
function headingTitle(text) {
  const title = text.trim();
  let end = title.length;
  while (end > 0 && title[end - 1] === "#") end -= 1;
  return end === 0 || /\s/.test(title[end - 1]) ? title.slice(0, end).trimEnd() : title;
}

function row(doc, line, tag) {
  const tr = element(doc, "tr");
  for (const cell of cells(line)) tr.appendChild(inline(doc, element(doc, tag), cell));
  return tr;
}

function blocks(doc, parent, lines, depth) {
  const startsBlock = (line) =>
    FENCE.test(line) || HEADING.test(line) || RULE.test(line) || QUOTE.test(line) || ITEM.test(line);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = FENCE.exec(line);
    if (fence) {
      const code = [];
      for (i += 1; i < lines.length && !lines[i].trim().startsWith(fence[1]); i += 1) code.push(lines[i]);
      i += 1;
      parent.appendChild(element(doc, "pre")).appendChild(element(doc, "code", code.join("\n")));
    } else if (!line.trim()) {
      i += 1;
    } else if (HEADING.test(line)) {
      const [, marks, title] = HEADING.exec(line);
      parent.appendChild(inline(doc, element(doc, `h${marks.length}`), headingTitle(title)));
      i += 1;
    } else if (RULE.test(line)) {
      parent.appendChild(element(doc, "hr"));
      i += 1;
    } else if (QUOTE.test(line)) {
      const quoted = [];
      for (; i < lines.length && QUOTE.test(lines[i]); i += 1) quoted.push(lines[i].replace(QUOTE, ""));
      const quote = parent.appendChild(element(doc, "blockquote"));
      if (depth < QUOTE_DEPTH) blocks(doc, quote, quoted, depth + 1);
      else quote.appendChild(element(doc, "p", quoted.join("\n")));
    } else if (ITEM.test(line)) {
      const list = parent.appendChild(element(doc, ITEM.exec(line)[1] ? "ol" : "ul"));
      for (; i < lines.length && lines[i].trim(); i += 1) {
        const item = ITEM.exec(lines[i]);
        if (item) list.appendChild(inline(doc, element(doc, "li"), item[2]));
        else if (startsBlock(lines[i])) break;
        else list.appendChild(inline(doc, element(doc, "li"), lines[i].trim())); // ciąg dalszy
      }
    } else if (i + 1 < lines.length && startsTable(line, lines[i + 1])) {
      const table = parent.appendChild(element(doc, "table"));
      table.appendChild(element(doc, "thead")).appendChild(row(doc, line, "th"));
      const body = table.appendChild(element(doc, "tbody"));
      for (i += 2; i < lines.length && lines[i].includes("|"); i += 1) body.appendChild(row(doc, lines[i], "td"));
    } else {
      const text = [];
      for (; i < lines.length && lines[i].trim() && !startsBlock(lines[i]); i += 1) text.push(lines[i].trim());
      parent.appendChild(inline(doc, element(doc, "p"), text.join(" ")));
    }
  }
  return parent;
}

/** Zamienia tekst Markdown na fragment DOM złożony wyłącznie z bezpiecznych elementów. */
export function renderMarkdown(source, doc = document) {
  const lines = String(source).replace(/\r\n?/g, "\n").split("\n");
  return blocks(doc, doc.createDocumentFragment(), lines, 0);
}
