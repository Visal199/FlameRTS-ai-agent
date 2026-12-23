import DOMPurify from "dompurify";
import { marked } from "marked";
import { memo, useMemo } from "react";
import type { Source } from "./api";
import { copy } from "./ui";

// Images are removed on purpose: a document could trick the model into writing an
// image link that sends private text to another site as soon as it is displayed.
const clean = DOMPurify();
clean.setConfig({
  FORBID_TAGS: ["img", "style", "form", "input", "svg", "math", "video", "audio", "picture", "source"],
  FORBID_ATTR: ["style", "class", "id"],
  ADD_ATTR: ["target"],
  RETURN_DOM_FRAGMENT: true, // must be set here: options given to sanitize() are ignored after setConfig()
});
// Classes are removed, so keep the language of a code block in a data attribute.
clean.addHook("beforeSanitizeAttributes", (node) => {
  const lang = node.tagName === "CODE" && /^language-([\w+#-]{1,20})/.exec(node.getAttribute("class") ?? "");
  if (lang) node.setAttribute("data-lang", lang[1]);
});
clean.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

function button(className: string, text: string, label?: string) {
  const el = document.createElement("button");
  el.type = "button";
  el.className = className;
  el.textContent = text;
  if (label) el.setAttribute("aria-label", label);
  return el;
}

/** Adds source buttons and code headers to the cleaned page parts, never to the text of the HTML. */
function render(text: string): string {
  const page = clean.sanitize(marked.parse(text, { async: false, gfm: true, breaks: true })) as unknown as DocumentFragment;
  const walker = document.createTreeWalker(page, NodeFilter.SHOW_TEXT);
  const found = [];
  while (walker.nextNode()) if (/⟦\d+⟧/.test(walker.currentNode.nodeValue!)) found.push(walker.currentNode as Text);
  for (const node of found) {
    node.replaceWith(...node.data.split(/(⟦\d+⟧)/).map((part) => {
      const n = /^⟦(\d+)⟧$/.exec(part)?.[1];
      if (!n) return part;
      const cite = button("cite", n, `Open source ${n}`);
      cite.dataset.n = n;
      return cite;
    }));
  }
  for (const pre of page.querySelectorAll("pre")) {
    const box = document.createElement("div"), bar = document.createElement("div"), name = document.createElement("span");
    box.className = "code";
    bar.className = "code-bar";
    name.textContent = pre.querySelector("code")?.dataset.lang ?? "code";
    bar.append(name, button("copy-code", "Copy"));
    pre.replaceWith(box);
    box.append(bar, pre);
  }
  const holder = document.createElement("div");
  holder.append(page);
  return holder.innerHTML;
}

export const Markdown = memo(function Markdown(
  { text, sources, open }: { text: string; sources: Source[]; open: (s: Source) => void },
) {
  const html = useMemo(() => ({ __html: render(text) }), [text]);
  return (
    <div
      className="prose"
      dangerouslySetInnerHTML={html}
      onClick={async (e) => {
        const target = e.target as HTMLElement;
        const n = target.closest<HTMLElement>(".cite")?.dataset.n;
        const source = sources.find((s) => s.n === Number(n));
        if (source) open(source);
        const copier = target.closest(".copy-code");
        if (copier) {
          copier.textContent = (await copy(copier.closest(".code")!.querySelector("pre")!.innerText)) ? "Copied" : "Couldn't copy";
          setTimeout(() => { copier.textContent = "Copy"; }, 1500);
        }
      }}
    />
  );
});
