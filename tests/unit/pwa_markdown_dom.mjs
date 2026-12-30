// Atrapa DOM dla testu podglądu Markdown (E16) — bez pakietów npm.
// Użycie: node pwa_markdown_dom.mjs <ścieżka do markdown.mjs>; Markdown na stdin.
// Wypisuje drzewo utworzone przez renderMarkdown: znaczniki, atrybuty, każdą ustawioną
// właściwość i tekst. Ocenę (co wolno) robi test w Pythonie.
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

function node(tag) {
  const state = { tag, attrs: {}, props: {}, children: [] };
  const add = (child) => state.children.push(typeof child === "string" ? text(child) : child);
  const api = {
    __state: state,
    appendChild: (child) => (add(child), child),
    append: (...items) => items.forEach(add),
    setAttribute: (name, value) => void (state.attrs[name] = String(value)),
  };
  return new Proxy(api, {
    set(_target, name, value) {
      state.props[String(name)] = String(value);
      return true;
    },
  });
}

function text(value) {
  return { __state: { tag: "#text", attrs: {}, props: { textContent: String(value) }, children: [] } };
}

function dump(item) {
  const { tag, attrs, props, children } = item.__state;
  return { tag, attrs, props, children: children.map(dump) };
}

const doc = {
  createElement: (tag) => node(String(tag).toLowerCase()),
  createTextNode: text,
  createDocumentFragment: () => node("#fragment"),
};

const { renderMarkdown } = await import(pathToFileURL(process.argv[2]).href);
process.stdout.write(JSON.stringify(dump(renderMarkdown(readFileSync(0, "utf8"), doc))));
