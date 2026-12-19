/* Smart Academic Advisor — per-user theme & language preferences.
   Stored in localStorage on this device, applied before first paint
   (this script is loaded in <head>) so there is no flash. */
(function () {
  "use strict";
  var THEME_KEY = "advisor-theme";
  var LANG_KEY = "advisor-lang";
  function read(key, fallback) {
    try { return localStorage.getItem(key) || fallback; } catch (e) { return fallback; }
  }
  function write(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* private mode */ }
  }
  var theme = read(THEME_KEY, "");
  if (theme !== "dark" && theme !== "light") {
    theme = (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches)
      ? "dark" : "light";
  }
  var lang = read(LANG_KEY, "ar");
  if (lang !== "en" && lang !== "ar") lang = "ar";

  var root = document.documentElement;
  root.setAttribute("data-theme", theme);
  root.setAttribute("lang", lang);
  root.setAttribute("dir", lang === "en" ? "ltr" : "rtl");
  window.ADVISOR_PREFS = { theme: theme, lang: lang };

  /* ---------- translation ---------- */
  var dict = {};
  var keys = [];
  var cache = {};
  function buildDict() {
    dict = {};
    [window.ADVISOR_I18N_STUDENT, window.ADVISOR_I18N_ADMIN].forEach(function (d) {
      if (d) Object.keys(d).forEach(function (k) { dict[k] = d[k]; });
    });
    keys = Object.keys(dict).sort(function (a, b) { return b.length - a.length; });
    cache = {};
  }
  function translateString(s) {
    if (!s || !/[\u0600-\u06FF]/.test(s)) return s;
    if (cache[s] !== undefined) return cache[s];
    var out = s;
    var trimmed = s.trim();
    if (dict[trimmed]) {
      out = s.replace(trimmed, dict[trimmed]);
    } else {
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        if (k.length >= 2 && out.indexOf(k) !== -1) {
          out = out.split(k).join(dict[k]);
        }
      }
    }
    cache[s] = out;
    return out;
  }
  var originals = new WeakMap();
  var ATTRS = ["placeholder", "title", "aria-label"];
  function skipNode(node) {
    var el = node.parentElement;
    if (!el) return true;
    if (el.closest("script,style,textarea,.user-row,.msg-row.user,[data-no-i18n]")) return true;
    return false;
  }
  function translateTree(scope) {
    if (lang !== "en" || !scope) return;
    var walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(function (node) {
      if (skipNode(node)) return;
      if (!originals.has(node)) originals.set(node, node.nodeValue);
      var orig = originals.get(node);
      var t = translateString(orig);
      if (t !== node.nodeValue) node.nodeValue = t;
    });
    if (scope.querySelectorAll) {
      scope.querySelectorAll("[placeholder],[title],[aria-label]").forEach(function (el) {
        ATTRS.forEach(function (a) {
          var v = el.getAttribute(a);
          if (!v || !/[\u0600-\u06FF]/.test(v)) return;
          var store = "__orig_" + a;
          if (!el[store]) el[store] = v;
          el.setAttribute(a, translateString(el[store]));
        });
      });
    }
    if (document.title && /[\u0600-\u06FF]/.test(document.title)) {
      if (!window.__origTitle) window.__origTitle = document.title;
      document.title = translateString(window.__origTitle);
    }
  }
  function restoreTree() {
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(function (node) {
      if (originals.has(node)) node.nodeValue = originals.get(node);
    });
    document.querySelectorAll("[placeholder],[title],[aria-label]").forEach(function (el) {
      ATTRS.forEach(function (a) {
        var store = "__orig_" + a;
        if (el[store]) el.setAttribute(a, el[store]);
      });
    });
    if (window.__origTitle) document.title = window.__origTitle;
  }

  /* Translate alert/confirm messages too. */
  var nativeAlert = window.alert.bind(window);
  var nativeConfirm = window.confirm.bind(window);
  window.alert = function (msg) {
    nativeAlert(lang === "en" ? translateString(String(msg)) : msg);
  };
  window.confirm = function (msg) {
    return nativeConfirm(lang === "en" ? translateString(String(msg)) : msg);
  };

  /* ---------- toggle UI ---------- */
  function buildControls() {
    if (document.getElementById("advisor-prefs")) return;
    var box = document.createElement("div");
    box.id = "advisor-prefs";
    box.setAttribute("data-no-i18n", "");
    var themeBtn = document.createElement("button");
    themeBtn.type = "button";
    themeBtn.id = "advisor-theme-toggle";
    var langBtn = document.createElement("button");
    langBtn.type = "button";
    langBtn.id = "advisor-lang-toggle";
    function label() {
      themeBtn.textContent = theme === "dark" ? "☀️" : "🌙";
      themeBtn.title = theme === "dark"
        ? (lang === "en" ? "Light mode" : "الوضع الفاتح")
        : (lang === "en" ? "Dark mode" : "الوضع الداكن");
      themeBtn.setAttribute("aria-label", themeBtn.title);
      langBtn.textContent = lang === "en" ? "عربي" : "EN";
      langBtn.title = lang === "en" ? "العربية" : "English";
      langBtn.setAttribute("aria-label", langBtn.title);
    }
    themeBtn.addEventListener("click", function () {
      theme = theme === "dark" ? "light" : "dark";
      write(THEME_KEY, theme);
      root.setAttribute("data-theme", theme);
      window.ADVISOR_PREFS.theme = theme;
      label();
    });
    langBtn.addEventListener("click", function () {
      lang = lang === "en" ? "ar" : "en";
      write(LANG_KEY, lang);
      root.setAttribute("lang", lang);
      root.setAttribute("dir", lang === "en" ? "ltr" : "rtl");
      window.ADVISOR_PREFS.lang = lang;
      label();
      if (lang === "en") { buildDict(); translateTree(document.body); }
      else restoreTree();
      document.dispatchEvent(new CustomEvent("advisor-lang-change", { detail: { lang: lang } }));
    });
    box.appendChild(themeBtn);
    box.appendChild(langBtn);
    /* Mount in the page header so the toggles never cover the chat
       input/send button; headerless pages get a fixed top corner. */
    var header = document.querySelector("header");
    if (header) {
      header.appendChild(box);
    } else {
      box.classList.add("advisor-prefs-floating");
      document.body.appendChild(box);
    }
    label();
  }

  /* Older cached pages may carry a bilingual placeholder
     ("اكتب سؤالك هنا... / Type your question here..."). Reduce it to the
     Arabic original so it shows in the chosen interface language only. */
  function normalizePlaceholders() {
    document.querySelectorAll("[placeholder]").forEach(function (el) {
      var v = el.getAttribute("placeholder") || "";
      if (/[\u0600-\u06FF]/.test(v) && v.indexOf(" / ") !== -1) {
        var ar = v.split(" / ").filter(function (p) {
          return /[\u0600-\u06FF]/.test(p);
        })[0];
        if (ar) {
          el.__orig_placeholder = ar.trim();
          el.setAttribute("placeholder",
            lang === "en" ? translateString(ar.trim()) : ar.trim());
        }
      }
    });
  }

  function init() {
    buildDict();
    normalizePlaceholders();
    buildControls();
    if (lang === "en") translateTree(document.body);
    var pending = false;
    var observer = new MutationObserver(function (mutations) {
      if (lang !== "en" || pending) return;
      pending = true;
      requestAnimationFrame(function () {
        pending = false;
        mutations.forEach(function (m) {
          m.addedNodes.forEach(function (n) {
            if (n.nodeType === 1) translateTree(n);
            else if (n.nodeType === 3 && !skipNode(n)) {
              if (!originals.has(n)) originals.set(n, n.nodeValue);
              var t = translateString(originals.get(n));
              if (t !== n.nodeValue) n.nodeValue = t;
            }
          });
          if (m.type === "characterData" && !skipNode(m.target)) {
            /* App code set new Arabic text: treat it as the original. */
            if (originals.get(m.target) !== m.target.nodeValue &&
                /[\u0600-\u06FF]/.test(m.target.nodeValue)) {
              originals.set(m.target, m.target.nodeValue);
            }
            var t2 = translateString(originals.get(m.target) || m.target.nodeValue);
            if (t2 !== m.target.nodeValue) m.target.nodeValue = t2;
          }
        });
      });
    });
    observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
