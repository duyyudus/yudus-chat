/* The script that reads a page as text for the model, and finds what it points at.
 *
 * It runs in a world of its own beside the page's scripts, which can't see or change it. What can
 * be clicked or filled in is written as `[kind number: name]`; a number stays with its element
 * until the page is left, so the model can use it in a later call. */
(() => {
  if (globalThis.yudus) return;
  const refs = new Map(),
    numbers = new WeakMap();
  // Frames from other sites, by number: this script can't look into them, but it runs in each of
  // them too, and session.py puts the texts together.
  const frames = new Map();
  const frameNumber = (el) => {
    for (const [n, r] of frames) if (r.deref() === el) return n;
    const n = frames.size + 1;
    frames.set(n, new WeakRef(el));
    return n;
  };
  const HUMAN = /recaptcha|hcaptcha|challenges\.cloudflare|arkoselabs|funcaptcha|captcha-delivery/i;
  let next = 1;
  const SKIP = new Set([
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "head",
    "link",
    "meta",
    "object",
  ]);
  const ROLES = new Set([
    "button",
    "link",
    "tab",
    "menuitem",
    "menuitemcheckbox",
    "menuitemradio",
    "option",
    "checkbox",
    "radio",
    "switch",
    "combobox",
    "textbox",
    "searchbox",
    "slider",
    "spinbutton",
    "treeitem",
  ]);
  const CONTROLS =
    'a[href],button,input,select,textarea,summary,[contenteditable=""],' +
    "[contenteditable=true]," +
    [...ROLES].map((r) => `[role=${r}]`).join(",");
  const one = (s) => (s || "").replace(/\s+/g, " ").trim();
  const cut = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
  const refOf = (el) => {
    let n = numbers.get(el);
    if (!n) {
      n = next++;
      numbers.set(el, n);
      refs.set(n, new WeakRef(el));
    }
    return n;
  };
  const styleOf = (el) => el.ownerDocument.defaultView.getComputedStyle(el);
  const rendered = (el) => {
    if (!el.getClientRects().length) return false;
    return styleOf(el).visibility === "visible";
  };
  const kindOf = (el) => {
    const tag = el.localName,
      role = (el.getAttribute("role") || "").split(" ")[0];
    if (tag === "input") {
      const t = el.type;
      if (t === "hidden") return null;
      if (["button", "submit", "reset", "image"].includes(t)) return "button";
      if (
        [
          "checkbox",
          "radio",
          "file",
          "password",
          "date",
          "time",
          "range",
          "color",
          "month",
          "week",
        ].includes(t)
      )
        return t === "date" || t === "time" || t === "month" || t === "week" ? t + " field" : t;
      if (t === "datetime-local") return "date and time field";
      return role === "combobox" ? "combobox" : "textbox";
    }
    if (tag === "select") return "select";
    if (tag === "textarea") return "textbox";
    if (ROLES.has(role)) return role.startsWith("menuitem") ? "menuitem" : role;
    if (tag === "a" && el.hasAttribute("href")) return "link";
    if (tag === "button" || tag === "summary") return "button";
    if (el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable))
      return "textbox";
    return null;
  };
  const textOf = (el, label = false) => {
    let out = "";
    const go = (n) => {
      if (n.nodeType === 3) {
        out += n.nodeValue;
        return;
      }
      if (n.nodeType !== 1 || (SKIP.has(n.localName) && n.localName !== "svg")) return;
      if (n.localName === "svg") {
        const t = n.querySelector("title");
        if (t) out += " " + t.textContent;
        return;
      }
      // A label's text without that of the field in it.
      if (label && ["select", "textarea", "input", "button"].includes(n.localName)) return;
      const st = styleOf(n);
      if (st.display === "none") return;
      if (n.localName === "img") {
        out += " " + (n.alt || "");
        return;
      }
      if (st.display !== "inline") out += " ";
      if (n.localName === "slot") {
        const a = n.assignedNodes();
        (a.length ? a : n.childNodes).forEach(go);
      } else (n.shadowRoot || n).childNodes.forEach(go);
      if (st.display !== "inline") out += " ";
    };
    go(el);
    return one(out);
  };
  const nameOf = (el) => {
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const t = one(
        by
          .split(/\s+/)
          .map((i) => {
            const e = el.getRootNode().getElementById?.(i);
            return e ? e.textContent : "";
          })
          .join(" "),
      );
      if (t) return t;
    }
    const label = one(el.getAttribute("aria-label"));
    if (label) return label;
    if (el.labels && el.labels.length) {
      const t = one([...el.labels].map((l) => textOf(l, true)).join(" "));
      if (t) return t;
    }
    if (el.localName === "input" && ["button", "submit", "reset"].includes(el.type))
      return one(el.value) || el.type;
    if (!["input", "select", "textarea"].includes(el.localName) && !el.isContentEditable) {
      const t = textOf(el);
      if (t) return t;
    }
    return one(
      el.getAttribute("placeholder") ||
        el.getAttribute("title") ||
        el.getAttribute("alt") ||
        el.getAttribute("name") ||
        "",
    );
  };
  const secret = (el) => {
    if (el.localName !== "input") return false;
    const auto = (el.autocomplete || el.getAttribute("autocomplete") || "").toLowerCase();
    if (el.type === "password" || /\bcc-|one-time-code|(new|current)-password/.test(auto))
      return true;
    return /card.?(number|num|no)\b|\bcvv|\bcvc|security.?code/i.test(
      [el.name, el.id, el.getAttribute("aria-label"), el.placeholder].join(" "),
    );
  };
  const address = (el) => {
    let u;
    try {
      u = new URL(el.href, el.baseURI);
    } catch {
      return "";
    }
    if (!/^https?:$/.test(u.protocol)) return u.protocol === "mailto:" ? u.href : "";
    return cut(u.origin === location.origin ? u.pathname + u.search + u.hash : u.href, 160);
  };
  const token = (el, kind) => {
    const state = [];
    let text = cut(nameOf(el), kind === "link" || kind === "button" ? 300 : 160);
    const tag = el.localName;
    if (kind === "link" && tag === "a") {
      const a = address(el);
      if (a) text += " → " + a;
    }
    if (
      kind === "textbox" ||
      kind === "combobox" ||
      / field$/.test(kind) ||
      ["range", "color", "slider", "spinbutton"].includes(kind)
    ) {
      const v =
        "value" in el && tag !== "button"
          ? el.value
          : tag === "input"
            ? ""
            : el.isContentEditable
              ? textOf(el)
              : el.getAttribute("aria-valuenow") || "";
      text += " = " + JSON.stringify(cut(secret(el) && v ? "(filled in)" : one(String(v)), 200));
    }
    if (kind === "password") text += el.value ? " (filled in)" : " (empty)";
    if (tag === "select") {
      text += " = " + JSON.stringify(one([...el.selectedOptions].map((o) => o.label).join(", ")));
      const all = [...el.options].map((o) => one(o.label)).filter(Boolean);
      text +=
        "; options: " +
        all.slice(0, 40).join(" | ") +
        (all.length > 40 ? ` | … (${all.length})` : "");
    }
    if (el.checked || el.getAttribute("aria-checked") === "true") state.push("checked");
    if (
      el.getAttribute("aria-selected") === "true" ||
      (el.hasAttribute("aria-current") && el.getAttribute("aria-current") !== "false")
    )
      state.push("current");
    if (el.getAttribute("aria-expanded") === "true") state.push("open");
    if (el.getAttribute("aria-expanded") === "false") state.push("closed");
    if (el.disabled || el.getAttribute("aria-disabled") === "true") state.push("disabled");
    if (el.required) state.push("required");
    if (el.validationMessage && el.matches(":user-invalid"))
      state.push("not valid: " + el.validationMessage);
    return `[${kind} ${refOf(el)}: ${text}${state.length ? " (" + state.join(", ") + ")" : ""}]`;
  };

  // `from`: the first free number (they are shared by all frames of a page). `inner`: this is
  // a frame.
  const read = (from, inner) => {
    next = Math.max(next, from);
    const outer = []; // frames from other sites, and the line that stands for each
    const lines = [];
    let cur = "",
      prefix = "",
      inRow = 0,
      quiet = 0,
      skipped = null;
    const brk = () => {
      if (inRow) {
        if (cur && !/\s$/.test(cur)) cur += " ";
        return;
      }
      const t = one(cur);
      if (t) {
        lines.push(prefix + t);
        prefix = "";
      }
      cur = "";
    };
    const add = (s) => {
      cur += s;
    };
    const walk = (n) => {
      if (n.nodeType === 3) {
        if (!quiet && n.parentElement && styleOf(n.parentElement).visibility === "visible")
          add(n.nodeValue);
        return;
      }
      if (n.nodeType !== 1 || n === skipped) return;
      const tag = n.localName;
      if (SKIP.has(tag)) return;
      const st = styleOf(n);
      if (st.display === "none") return;
      if (n.getAttribute("aria-hidden") === "true" && !n.querySelector("input,select,textarea"))
        return;
      if (tag === "br") {
        brk();
        return;
      }
      if (tag === "hr") {
        brk();
        return;
      }
      const inline = st.display.startsWith("inline") || st.display === "contents";
      if (tag === "label" && n.control && n.control.type !== "hidden") {
        const c = n.control;
        if (!rendered(c) && ["checkbox", "radio", "file"].includes(c.type)) {
          if (!inline) brk();
          add(` [${c.type} ${refOf(n)}: ${cut(textOf(n), 160)}${c.checked ? " (checked)" : ""}] `);
          if (!inline) brk();
          return;
        }
        quiet++;
        children(n);
        quiet--; // its text is the control's name
        return;
      }
      let kind = kindOf(n);
      if (
        !kind &&
        st.cursor === "pointer" &&
        n.parentElement &&
        tag !== "label" &&
        styleOf(n.parentElement).cursor !== "pointer" &&
        !n.querySelector(CONTROLS) &&
        !n.closest("label") &&
        (textOf(n) || n.getAttribute("aria-label") || n.title)
      )
        kind = "button";
      if (kind) {
        if (!rendered(n) && !(n.children.length && [...n.children].some(rendered))) return;
        const heading = n.querySelector("h1,h2,h3,h4,h5,h6");
        if (heading && !inRow) {
          brk();
          prefix = "#".repeat(+heading.localName[1]) + " ";
        } else if (!inline) brk();
        add(" " + token(n, kind) + " ");
        if (!inline || heading) brk();
        return;
      }
      if (tag === "img") {
        const a = one(n.alt);
        if (a.length > 2 && !quiet && rendered(n)) add(` (picture: ${cut(a, 200)}) `);
        return;
      }
      if (tag === "video" || tag === "audio" || tag === "canvas") {
        if (rendered(n)) {
          brk();
          add(tag === "canvas" ? "(a drawing: only a picture shows it)" : `(${tag})`);
          brk();
        }
        return;
      }
      if (tag === "iframe" || tag === "frame") {
        const r = n.getBoundingClientRect();
        if (r.width < 60 || r.height < 30 || st.visibility !== "visible") return;
        let d = null;
        try {
          d = n.contentDocument;
        } catch {}
        brk();
        if (d && d.body) walk(d.body);
        else {
          let h = "";
          try {
            h = new URL(n.src).hostname;
          } catch {}
          if (HUMAN.test(n.src)) {
            add("(a check that the user is human: only the user can do it, in the browser pane)");
            brk();
            return;
          }
          if (!inRow) {
            outer.push({ line: lines.length, number: frameNumber(n) });
            // Shown if the frame can't be read.
          }
          add(
            `(a frame${h ? " from " + h : ""}${n.title ? ", " + JSON.stringify(cut(one(n.title), 80)) : ""}: only a picture shows it)`,
          );
        }
        brk();
        return;
      }
      if (tag === "pre" && !inRow) {
        brk();
        for (const l of n.innerText.split("\n")) lines.push(l.replace(/\s+$/, ""));
        return;
      }
      if (/^h[1-6]$/.test(tag) && !inRow) {
        brk();
        prefix = "#".repeat(+tag[1]) + " ";
        children(n);
        brk();
        prefix = "";
        return;
      }
      if (tag === "li" && !inRow) {
        brk();
        prefix = "- ";
        children(n);
        brk();
        prefix = "";
        return;
      }
      if (tag === "tr" && !n.querySelector("table")) {
        brk();
        inRow++;
        let first = true;
        for (const c of n.children) {
          if (!first) add(" | ");
          first = false;
          walk(c);
        }
        inRow--;
        brk();
        return;
      }
      if (!inline) brk();
      children(n);
      if (!inline) brk();
      else if (st.display !== "inline") add(" ");
    };
    const children = (n) => {
      if (n.localName === "slot") {
        const a = n.assignedNodes();
        (a.length ? a : n.childNodes).forEach(walk);
        return;
      }
      (n.shadowRoot || n).childNodes.forEach(walk);
    };
    const dialogs = [
      ...document.querySelectorAll(
        "dialog[open],[aria-modal=true],[role=dialog],[role=alertdialog]",
      ),
    ].filter((d) => {
      const r = d.getBoundingClientRect();
      return (
        r.width > 20 && r.height > 20 && rendered(d) && d.getAttribute("aria-hidden") !== "true"
      );
    });
    // A frame that lies over the page, such as a cookie notice from another site.
    const over = [...document.querySelectorAll("iframe")].filter((f) => {
      const r = f.getBoundingClientRect();
      if (r.width * r.height < innerWidth * innerHeight * 0.08 || !rendered(f)) return false;
      let fixed = false;
      for (let n = f; n && !fixed; n = n.parentElement) fixed = styleOf(n).position === "fixed";
      const x = Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2));
      const y = Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2));
      return fixed && deepHit(document, x, y) === f;
    });
    const top = inner ? null : dialogs[dialogs.length - 1] || over[0];
    if (top) {
      lines.push("(Open over the page:)");
      walk(top);
      brk();
      lines.push("(The page behind it:)");
      skipped = top;
    }
    if (document.body) walk(document.body);
    brk();
    let status = 0;
    try {
      status = performance.getEntriesByType("navigation")[0].responseStatus || 0;
    } catch {}
    return {
      title: one(document.title),
      url: location.href,
      type: document.contentType,
      status,
      lines,
      outer,
      next,
    };
  };

  const elementOf = (ref) => {
    const el = refs.get(ref) && refs.get(ref).deref();
    return el && el.isConnected ? el : null;
  };
  const coverOf = (hit) =>
    cut(
      `${hit.localName}${hit.id ? "#" + hit.id : ""} ${JSON.stringify(cut(textOf(hit), 80))}`,
      140,
    );
  // Where a point of a frame is on this page, which is scrolled if that doesn't show.
  const inFrame = async (number, x, y) => {
    const el = frameElement(number);
    if (!el || !el.isConnected) return { gone: true };
    const at = () => {
      const r = el.getBoundingClientRect();
      return { x: r.left + el.clientLeft + x, y: r.top + el.clientTop + y };
    };
    let p = at();
    if (p.x < 0 || p.y < 0 || p.x >= innerWidth || p.y >= innerHeight) {
      const by = { left: p.x - innerWidth / 2, top: p.y - innerHeight / 2, behavior: "instant" };
      window.scrollBy(by);
      await new Promise((r) => setTimeout(r, 100));
      p = at();
    }
    const hit = deepHit(document, p.x, p.y);
    return { ...p, covered: !hit ? "hidden" : within(el, hit) ? "" : coverOf(hit) };
  };
  const frameElement = (number) => (frames.get(number) ? frames.get(number).deref() : null);
  const deepHit = (doc, x, y) => {
    let hit = doc.elementFromPoint(x, y);
    while (hit && hit.shadowRoot) {
      const inner = hit.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === hit) break;
      hit = inner;
    }
    return hit;
  };
  const within = (el, hit) => {
    for (let n = hit; n; n = n.parentNode || n.host) if (n === el) return true;
    return false;
  };
  // What something is part of, in words: "Tea" for the Remove button beside it. Without that,
  // buttons of a list can't be told apart.
  const itemOf = (el, kind) => {
    const known = [textOf(el), nameOf(el), ""];
    const row = el.closest("tr, li, article, [role=row], [role=listitem], [role=option]");
    if (row && row !== el) {
      const text = textOf(row, true) || textOf(row);
      return known.includes(text) ? "" : text;
    }
    if (["textbox", "select"].includes(kind) || / field$/.test(kind)) return "";
    const whole =
      "body, main, form, fieldset, section, nav, header, footer, dialog, [role=dialog], [role=main]";
    for (let a = el.parentElement; a && !a.matches(whole); a = a.parentElement) {
      const text = textOf(a, true);
      if (!known.includes(text)) return text.length <= 200 ? text : "";
    }
    return "";
  };
  const describe = (ref) => {
    const el = elementOf(ref);
    if (!el) return null;
    let kind = kindOf(el) || "button";
    if (el.localName === "label" && el.control) kind = el.control.type;
    const link = kind === "link" && el.localName === "a" ? el.href : "";
    const plain =
      /^https?:/.test(link) &&
      !el.hasAttribute("download") &&
      link.split("#")[0] !== location.href.split("#")[0];
    return {
      kind,
      name: cut(nameOf(el) || textOf(el), 120),
      to: el.href ? String(el.href) : "",
      row: cut(itemOf(el, kind), 300),
      secret: secret(el),
      link: plain ? link : "",
      disabled: !!el.disabled || el.getAttribute("aria-disabled") === "true",
      native: / field$/.test(kind) || kind === "range" || kind === "color",
    };
  };
  const locate = async (ref) => {
    const el = elementOf(ref);
    if (!el) return { gone: true };
    el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    await new Promise((r) => {
      requestAnimationFrame(() => r());
      setTimeout(r, 100);
    });
    const box =
      [...el.getClientRects()].find((r) => r.width > 1 && r.height > 1) ||
      el.getBoundingClientRect();
    let x = box.left + box.width / 2,
      y = box.top + box.height / 2;
    const hit = deepHit(el.ownerDocument, x, y);
    let covered = "";
    if (box.width < 1 || box.height < 1) covered = "hidden";
    else if (
      hit &&
      !within(el, hit) &&
      !(hit.contains(el) && styleOf(el).pointerEvents === "none") &&
      !(el.labels && [...el.labels].some((l) => within(l, hit))) &&
      !(el.control && within(el.control, hit))
    )
      covered = coverOf(hit);
    for (let w = el.ownerDocument.defaultView; w !== window && w.frameElement; w = w.parent) {
      const f = w.frameElement.getBoundingClientRect();
      x += f.left + w.frameElement.clientLeft;
      y += f.top + w.frameElement.clientTop;
    }
    return { x, y, covered };
  };
  const focus = (ref) => {
    const el = elementOf(ref);
    if (!el) return false;
    el.focus();
    if (el.select) el.select();
    else if (el.isContentEditable) {
      const s = el.ownerDocument.getSelection();
      s.selectAllChildren(el);
    }
    return true;
  };
  const fire = (el) => {
    for (const t of ["input", "change"])
      el.dispatchEvent(new Event(t, { bubbles: true, composed: true }));
  };
  const setValue = (ref, value) => {
    const el = elementOf(ref);
    if (!el) return null;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(el, value);
    fire(el);
    return el.value;
  };
  const valueOf = (ref) => {
    const el = elementOf(ref);
    return el ? ("value" in el ? el.value : textOf(el)) : null;
  };
  // The option meant by `wanted`: {label, value}, or {options} to choose from if there is none.
  const option = (ref, wanted) => {
    const el = elementOf(ref);
    if (!el) return { gone: true };
    if (el.localName !== "select") return { other: true };
    const w = one(wanted).toLowerCase(),
      all = [...el.options];
    const o =
      all.find((o) => one(o.label).toLowerCase() === w) ||
      all.find((o) => o.value.toLowerCase() === w) ||
      (w &&
        all.filter((o) => one(o.label).toLowerCase().includes(w)).length === 1 &&
        all.find((o) => one(o.label).toLowerCase().includes(w)));
    if (!o) return { options: all.map((o) => one(o.label)).slice(0, 80) };
    if (o.disabled)
      return {
        options: all
          .filter((o) => !o.disabled)
          .map((o) => one(o.label))
          .slice(0, 80),
      };
    return { label: one(o.label), value: o.value };
  };
  // With a value, exactly the option of that label and value, or none.
  const choose = (ref, wanted, value = null) => {
    const found = value === null ? option(ref, wanted) : { label: wanted, value };
    if (found.label === undefined) return found;
    const el = elementOf(ref);
    if (!el || el.localName !== "select") return { gone: true };
    const o = [...el.options].find(
      (o) => one(o.label) === found.label && o.value === found.value && !o.disabled,
    );
    if (!o) return { changed: true };
    el.value = o.value;
    o.selected = true;
    fire(el);
    return { chosen: found.label };
  };
  const settle = (still, most) =>
    new Promise((done) => {
      let timer;
      const finish = () => {
        seen.disconnect();
        clearTimeout(timer);
        clearTimeout(cap);
        done(true);
      };
      const seen = new MutationObserver(() => {
        clearTimeout(timer);
        timer = setTimeout(finish, still);
      });
      seen.observe(document, {
        subtree: true,
        childList: true,
        attributes: true,
        characterData: true,
      });
      timer = setTimeout(finish, still);
      const cap = setTimeout(finish, most);
    });
  const scroll = (ref, where) => {
    if (ref) {
      const el = elementOf(ref);
      if (!el) return false;
      el.scrollIntoView({ block: "center", behavior: "instant" });
      return true;
    }
    const root = document.scrollingElement || document.documentElement;
    const by = innerHeight * 0.85;
    root.scrollTo({
      top:
        where === "top"
          ? 0
          : where === "bottom"
            ? root.scrollHeight
            : root.scrollTop + (where === "up" ? -by : by),
      behavior: "instant",
    });
    return true;
  };
  // For the pane: what the user has selected (to copy), and the list under the pointer, whose
  // menu the browser draws in a window of its own that no picture of the page shows.
  const selected = () => {
    const a = document.activeElement;
    if (
      a &&
      a.type !== "password" &&
      typeof a.selectionStart === "number" &&
      a.selectionEnd > a.selectionStart
    )
      return a.value.slice(a.selectionStart, a.selectionEnd);
    return String(getSelection());
  };
  const listAt = (x, y) => {
    const el = deepHit(document, x, y);
    if (el && el.localName === "iframe") {
      const r = el.getBoundingClientRect();
      const inside = { x: x - r.left - el.clientLeft, y: y - r.top - el.clientTop };
      return { frame: frameNumber(el), ...inside };
    }
    if (!el || el.localName !== "select" || el.disabled || el.multiple || el.size > 1) return null;
    const r = el.getBoundingClientRect();
    refs.set(0, new WeakRef(el));
    return {
      ref: 0,
      x: r.left,
      y: r.bottom,
      width: r.width,
      options: [...el.options].filter((o) => !o.disabled && !o.hidden).map((o) => one(o.label)),
      value: one(el.selectedOptions[0]?.label),
    };
  };
  globalThis.yudus = {
    read,
    describe,
    locate,
    focus,
    setValue,
    valueOf,
    option,
    choose,
    settle,
    scroll,
    selected,
    listAt,
    inFrame,
    frameElement,
  };
})();
