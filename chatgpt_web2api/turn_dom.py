"""Read-only probes for keyed turns in the ChatGPT web interface."""
import json

from .selectors import selectors

BASELINE = (
    "JSON.stringify({path:location.pathname, keys:Array.from(document.querySelectorAll("
    + json.dumps(selectors()["turn"]["root"])
    + "), n=>n.dataset.turnKey)})"
)

PROBE = r"""(function(base, prompt, pinned, selectors) {
  const clean = s => s.replace(/\s+/g,' ').trim();
  const path = location.pathname;
  if ((base.path.includes('/c/') && path !== base.path) ||
      (!base.path.includes('/c/') && path !== base.path && !path.includes('/c/')))
    return JSON.stringify({error:'active conversation changed'});
  const scope = document.querySelector('main') || document;
  const roots = [...scope.querySelectorAll(selectors.root)];
  const candidates = roots.filter(n => !base.keys.includes(n.dataset.turnKey) &&
    (!pinned || n.dataset.turnKey === pinned));
  const results = [];
  for (const root of candidates) {
    const state = root.querySelector(selectors.state);
    if (!state) continue;
    const user = [...state.querySelectorAll(selectors.user)]
      .find(n => clean(n.innerText) === clean(prompt));
    const full = state.innerText;
    const marker = /(?:^|\n)\s*ChatGPT said:[ \t]*(?:\n[ \t]*)?/g;
    const matches = [...full.matchAll(marker)];
    const split = matches.length === 1 ? matches[0] : null;
    const prefix = split && full.slice(0,split.index).replace(/^\s*You said:\s*/,'');
    if (!pinned && !(user && clean(user.innerText) === clean(prompt)) &&
        !(prefix && clean(prefix) === clean(prompt))) continue;
    const parts = [...state.querySelectorAll(selectors.assistant)]
      .filter(n => !n.closest('[data-message-author-role=user],.result-thinking,[data-markdown-copy=exclude]') &&
        (!user || (!user.contains(n) && (user.compareDocumentPosition(n) & 4))));
    // Read rendered text, retaining line breaks while excluding control labels.
    const read = node => {
      const clone = node.cloneNode(true);
      clone.querySelectorAll('button,.turn-action-controls,[data-markdown-copy=exclude],.result-thinking').forEach(n=>n.remove());
      clone.style.cssText='position:fixed;left:-100000px;pointer-events:none';
      document.body.append(clone);
      try { return clone.innerText.trim(); } finally { clone.remove(); }
    };
    let text = parts.map(read).join('\n\n');
    if (!text && split) {
      const cleaned = read(state);
      const boundaries = [...cleaned.matchAll(marker)];
      if (boundaries.length === 1) text = cleaned.slice(boundaries[0].index + boundaries[0][0].length).trim();
    }
    results.push({key:root.dataset.turnKey,path,state:state.dataset.talvtTurnState,text});
  }
  return JSON.stringify(results.length > 1 ? {error:'ambiguous new turns'} : results[0] || {keyed: roots.length > 0});
})"""


def probe(baseline, prompt, key):
    return PROBE + '(' + ','.join(json.dumps(x) for x in (baseline, prompt, key, selectors()["turn"])) + ')'
