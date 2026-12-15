/**
 * AstroAllAPI Chat & Voice Universal Embed SDK (chat.astroallapi.com/sdk/astro-chat.js)
 * Drop into any website (HTML, React, Next.js, Shopify, PHP, Laravel, WordPress).
 * Provides:
 *   1. Auto-rendered Astrologer Directory Grid inside [data-astro-directory]
 *   2. Locked 1-on-1 Consultation Drawer (no in-chat astrologer switching)
 *   3. SSE Streaming Text Replies, Voice Consultation Mic Recording, On-Demand Listen TTS, Deep Dive & CTAs
 */
(function (window, document) {
  "use strict";

  var SDK = {
    config: {
      baseUrl: "",
      apiKey: "",
      externalUserId: "",
      lang: "en",
      dob: "",
      tob: "12:00",
      lat: 28.6139,
      lon: 77.2090,
      tz: 5.5,
      place: "",
      name: "",
      themeColor: "#6d28d9",
      floating: false,
      floatingAstrologer: ""
    },
    state: {
      brandName: "Astrology Consultation",
      astrologers: [],
      selectedAstrologer: null,
      kundli: null,
      history: [],
      enduserCredits: 0,
      isOpen: false,
      isBusy: false,
      mediaRecorder: null,
      audioChunks: [],
      recording: false
    },
    els: {}
  };

  function detectScriptConfig() {
    var scripts = document.querySelectorAll("script[data-astro-key], script[src*='astro-chat.js']");
    var s = scripts.length ? scripts[scripts.length - 1] : null;
    if (!s) return {};
    var src = s.getAttribute("src") || "";
    var inferredBase = "";
    try {
      inferredBase = src ? new URL(src, window.location.href).origin : window.location.origin;
    } catch (e) {
      inferredBase = window.location.origin;
    }
    return {
      baseUrl: (s.getAttribute("data-base-url") || inferredBase).replace(/\/+$/, ""),
      apiKey: s.getAttribute("data-astro-key") || "",
      externalUserId: s.getAttribute("data-user-id") || "",
      lang: s.getAttribute("data-lang") || "en",
      dob: s.getAttribute("data-dob") || "",
      tob: s.getAttribute("data-tob") || "12:00",
      lat: parseFloat(s.getAttribute("data-lat") || "28.6139"),
      lon: parseFloat(s.getAttribute("data-lon") || "77.2090"),
      tz: parseFloat(s.getAttribute("data-tz") || "5.5"),
      place: s.getAttribute("data-place") || "",
      name: s.getAttribute("data-name") || "",
      floating: s.getAttribute("data-floating") === "true",
      floatingAstrologer: s.getAttribute("data-astrologer") || ""
    };
  }

  function getOrCreateUserId() {
    if (SDK.config.externalUserId) return SDK.config.externalUserId;
    var key = "astro_chat_guest_uid";
    try {
      var v = window.localStorage.getItem(key);
      if (v) return v;
      v = "web_" + Math.random().toString(36).slice(2, 11);
      window.localStorage.setItem(key, v);
      return v;
    } catch (e) {
      return "web_guest";
    }
  }

  function injectStyles() {
    if (document.getElementById("astro-chat-sdk-styles")) return;
    var css = [
      ":root{--astro-accent:" + (SDK.config.themeColor || "#6d28d9") + ";}",
      ".ac-dir-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(285px,1fr));gap:20px;font-family:Inter,system-ui,sans-serif;}",
      ".ac-dir-card{background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:20px;box-shadow:0 6px 20px rgba(15,23,42,.05);display:flex;flex-direction:column;justify-content:space-between;transition:transform .18s,box-shadow .18s;color:#0f172a;}",
      ".ac-dir-card:hover{transform:translateY(-3px);box-shadow:0 12px 28px rgba(15,23,42,.10);}",
      ".ac-dir-top{display:flex;gap:14px;align-items:flex-start;}",
      ".ac-avatar{width:54px;height:54px;border-radius:14px;background:linear-gradient(135deg,#f5f3ff,#ede9fe);display:flex;align-items:center;justify-content:center;font-size:28px;flex-shrink:0;}",
      ".ac-badge{display:inline-block;font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;background:#fef3c7;color:#92400e;margin-left:6px;}",
      ".ac-tags{display:flex;flex-wrap:wrap;gap:6px;margin:12px 0;}",
      ".ac-tag{font-size:11px;padding:3px 9px;border-radius:999px;background:#f1f5f9;color:#475569;font-weight:500;}",
      ".ac-stats{display:flex;gap:14px;font-size:12px;color:#64748b;margin-bottom:14px;}",
      ".ac-actions{display:flex;gap:8px;align-items:center;margin-top:8px;}",
      ".ac-btn-primary{flex:1;background:var(--astro-accent);color:#fff;border:none;border-radius:10px;padding:10px 14px;font-weight:600;cursor:pointer;font-size:13px;}",
      ".ac-btn-sample{background:#f8fafc;border:1px solid #cbd5e1;color:#334155;border-radius:10px;padding:9px 12px;cursor:pointer;font-size:12px;font-weight:600;}",
      ".ac-fab{position:fixed;right:22px;bottom:22px;z-index:99990;background:var(--astro-accent);color:#fff;border:none;border-radius:999px;padding:13px 20px;font-weight:700;font-size:14px;cursor:pointer;box-shadow:0 12px 30px rgba(0,0,0,.22);font-family:Inter,system-ui,sans-serif;}",
      ".ac-drawer-backdrop{position:fixed;inset:0;background:rgba(15,23,42,.55);z-index:99995;display:none;justify-content:flex-end;font-family:Inter,system-ui,sans-serif;}",
      ".ac-drawer-backdrop.open{display:flex;}",
      ".ac-drawer{width:100%;max-width:440px;height:100%;background:#ffffff;display:flex;flex-direction:column;box-shadow:-12px 0 40px rgba(0,0,0,.2);color:#0f172a;}",
      ".ac-header{background:var(--astro-accent);color:#fff;padding:14px 16px;display:flex;align-items:center;justify-content:space-between;gap:10px;}",
      ".ac-header-left{display:flex;align-items:center;gap:10px;}",
      ".ac-credit-pill{background:rgba(255,255,255,.18);padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;}",
      ".ac-hbtn{background:rgba(255,255,255,.16);border:none;color:#fff;border-radius:8px;padding:5px 9px;cursor:pointer;font-size:12px;}",
      ".ac-kundli-bar{background:#f8fafc;border-bottom:1px solid #e2e8f0;padding:10px 14px;font-size:12px;}",
      ".ac-messages{flex:1;overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:12px;background:#f8fafc;}",
      ".ac-msg{max-width:86%;padding:11px 14px;border-radius:14px;font-size:13.5px;line-height:1.52;word-wrap:break-word;}",
      ".ac-msg.user{align-self:flex-end;background:var(--astro-accent);color:#fff;border-bottom-right-radius:4px;}",
      ".ac-msg.assistant{align-self:flex-start;background:#fff;border:1px solid #e2e8f0;color:#0f172a;border-bottom-left-radius:4px;}",
      ".ac-msg-tools{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;}",
      ".ac-tool-btn{font-size:11px;padding:4px 9px;border-radius:999px;border:1px solid #cbd5e1;background:#f8fafc;color:#334155;cursor:pointer;font-weight:600;}",
      ".ac-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px;}",
      ".ac-chip{font-size:12px;padding:6px 11px;border-radius:999px;border:1px solid var(--astro-accent);color:var(--astro-accent);background:#fff;cursor:pointer;font-weight:500;}",
      ".ac-cta-card{margin-top:8px;background:#faf5ff;border:1px solid #ddd6fe;border-radius:10px;padding:10px 12px;display:flex;justify-content:space-between;align-items:center;gap:10px;}",
      ".ac-cta-card a{background:var(--astro-accent);color:#fff;text-decoration:none;font-size:11.5px;font-weight:700;padding:6px 11px;border-radius:8px;white-space:nowrap;}",
      ".ac-input-bar{border-top:1px solid #e2e8f0;padding:10px 12px;display:flex;gap:8px;align-items:center;background:#fff;}",
      ".ac-input{flex:1;border:1px solid #cbd5e1;border-radius:10px;padding:9px 12px;font-size:13.5px;outline:none;}",
      ".ac-send-btn{background:var(--astro-accent);color:#fff;border:none;border-radius:10px;padding:9px 14px;font-weight:700;cursor:pointer;font-size:13px;}",
      ".ac-mic-btn{background:#f1f5f9;border:1px solid #cbd5e1;border-radius:10px;padding:8px 10px;cursor:pointer;font-size:14px;}",
      ".ac-mic-btn.rec{background:#fee2e2;border-color:#ef4444;color:#b91c1c;}"
    ].join("");
    var st = document.createElement("style");
    st.id = "astro-chat-sdk-styles";
    st.textContent = css;
    document.head.appendChild(st);
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderMarkdownBasic(text) {
    var safe = escapeHtml(text || "");
    safe = safe.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    safe = safe.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener" style="color:var(--astro-accent);font-weight:600;text-decoration:underline;">$1</a>');
    safe = safe.replace(/\n/g, "<br>");
    return safe;
  }

  async function apiFetch(path, opts) {
    var headers = Object.assign({ "x-api-key": SDK.config.apiKey }, (opts && opts.headers) || {});
    var res = await fetch(SDK.config.baseUrl + path, Object.assign({}, opts || {}, { headers: headers }));
    var json = await res.json().catch(function () { return {}; });
    if (!res.ok) {
      var msg = (json.detail && json.detail.error) || json.error || ("HTTP " + res.status);
      throw new Error(msg);
    }
    return json.response || json;
  }

  function renderDirectoryContainers() {
    var containers = document.querySelectorAll("[data-astro-directory]");
    if (!containers.length) return;
    containers.forEach(function (box) {
      if (!SDK.state.astrologers.length) {
        box.innerHTML = '<div style="padding:20px;color:#64748b;">No active astrologers configured yet.</div>';
        return;
      }
      var html = '<div class="ac-dir-grid">' + SDK.state.astrologers.map(function (a) {
        var tags = (a.specialty_tags || []).slice(0, 4).map(function (t) {
          return '<span class="ac-tag">' + escapeHtml(t) + "</span>";
        }).join("");
        return '<div class="ac-dir-card">'
          + '<div>'
          + '  <div class="ac-dir-top">'
          + '    <div class="ac-avatar">' + escapeHtml(a.icon_url || "✨") + '</div>'
          + '    <div>'
          + '      <div style="font-weight:700;font-size:16px;">' + escapeHtml(a.name) + (a.is_prime ? '<span class="ac-badge">Prime</span>' : '') + '</div>'
          + '      <div style="font-size:12.5px;color:#64748b;margin-top:2px;">' + escapeHtml(a.title) + '</div>'
          + '    </div>'
          + '  </div>'
          + '  <div class="ac-tags">' + tags + '</div>'
          + '  <p style="font-size:13px;color:#475569;line-height:1.45;margin:0 0 12px;">' + escapeHtml(a.bio) + '</p>'
          + '  <div class="ac-stats">'
          + '    <span>⭐ ' + a.stats.star_rating + ' (' + a.stats.reviews_count + ')</span>'
          + '    <span>👥 ' + a.stats.total_users + '+</span>'
          + (SDK.state.enforceEnduserCredits ? ('    <span>💬 ' + a.pricing.text_chat_credits + ' cr/msg · 🎤 ' + a.pricing.voice_chat_credits + ' cr</span>') : '')
          + '  </div>'
          + '</div>'
          + '<div class="ac-actions">'
          + '  <button type="button" class="ac-btn-sample" data-sample-slug="' + escapeHtml(a.slug) + '">🔊 Voice Sample</button>'
          + '  <button type="button" class="ac-btn-primary" data-consult-slug="' + escapeHtml(a.slug) + '">Consult ' + escapeHtml(a.name.split(" ")[0]) + ' →</button>'
          + '</div>'
          + '</div>';
      }).join("") + "</div>";
      box.innerHTML = html;

      box.querySelectorAll("[data-consult-slug]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          SDK.open(btn.getAttribute("data-consult-slug"));
        });
      });
      box.querySelectorAll("[data-sample-slug]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          playAstrologerSample(btn.getAttribute("data-sample-slug"), btn);
        });
      });
    });
  }

  function playAstrologerSample(slug, btn) {
    var locale = SDK.config.lang === "hi" ? "hi-IN" : "en-IN";
    var url = SDK.config.baseUrl + "/v1/astrologer-sample/" + encodeURIComponent(slug) + "?locale=" + locale + "&api_key=" + encodeURIComponent(SDK.config.apiKey);
    var prev = btn.textContent;
    btn.textContent = "Playing…";
    var audio = new Audio(url);
    audio.onended = function () { btn.textContent = prev; };
    audio.onerror = function () { btn.textContent = prev; };
    audio.play().catch(function () { btn.textContent = prev; });
  }

  function ensureDrawer() {
    if (SDK.els.backdrop) return;
    var wrap = document.createElement("div");
    wrap.className = "ac-drawer-backdrop";
    wrap.innerHTML = [
      '<div class="ac-drawer" role="dialog" aria-modal="true">',
      '  <div class="ac-header">',
      '    <div class="ac-header-left">',
      '      <span id="ac-h-icon" style="font-size:24px;">✨</span>',
      '      <div>',
      '        <div id="ac-h-name" style="font-weight:700;font-size:15px;">Astrologer</div>',
      '        <div id="ac-h-title" style="font-size:11.5px;opacity:.88;">Vedic Consultation</div>',
      '      </div>',
      '    </div>',
      '    <div style="display:flex;align-items:center;gap:6px;">',
      '      <span class="ac-credit-pill" id="ac-credits-pill">0 cr</span>',
      '      <button type="button" class="ac-hbtn" id="ac-lang-btn">EN</button>',
      '      <button type="button" class="ac-hbtn" id="ac-reset-btn" title="Reset History">↺</button>',
      '      <button type="button" class="ac-hbtn" id="ac-close-btn">✕</button>',
      '    </div>',
      '  </div>',
      '  <div class="ac-kundli-bar" id="ac-kundli-bar"></div>',
      '  <div class="ac-messages" id="ac-messages"></div>',
      '  <form class="ac-input-bar" id="ac-form">',
      '    <button type="button" class="ac-mic-btn" id="ac-mic-btn" title="Hold or click to speak">🎤</button>',
      '    <input type="text" class="ac-input" id="ac-input" placeholder="Ask about career, marriage, dosha, timing..." autocomplete="off" />',
      '    <button type="submit" class="ac-send-btn" id="ac-send-btn">Send</button>',
      '  </form>',
      '</div>'
    ].join("");
    document.body.appendChild(wrap);

    SDK.els = {
      backdrop: wrap,
      icon: document.getElementById("ac-h-icon"),
      name: document.getElementById("ac-h-name"),
      title: document.getElementById("ac-h-title"),
      creditsPill: document.getElementById("ac-credits-pill"),
      langBtn: document.getElementById("ac-lang-btn"),
      resetBtn: document.getElementById("ac-reset-btn"),
      closeBtn: document.getElementById("ac-close-btn"),
      kundliBar: document.getElementById("ac-kundli-bar"),
      messages: document.getElementById("ac-messages"),
      form: document.getElementById("ac-form"),
      input: document.getElementById("ac-input"),
      sendBtn: document.getElementById("ac-send-btn"),
      micBtn: document.getElementById("ac-mic-btn")
    };

    SDK.els.closeBtn.onclick = function () { SDK.close(); };
    wrap.onclick = function (e) { if (e.target === wrap) SDK.close(); };
    SDK.els.langBtn.onclick = function () {
      SDK.config.lang = SDK.config.lang === "hi" ? "en" : "hi";
      SDK.els.langBtn.textContent = SDK.config.lang.toUpperCase();
    };
    SDK.els.resetBtn.onclick = resetActiveChat;
    SDK.els.form.onsubmit = function (e) {
      e.preventDefault();
      var txt = SDK.els.input.value.trim();
      if (txt && !SDK.state.isBusy) {
        SDK.els.input.value = "";
        sendMessage(txt);
      }
    };
    SDK.els.micBtn.onclick = toggleMicRecording;
  }

  function renderKundliBanner() {
    var k = SDK.state.kundli;
    if (k && (k.moon_sign || k.ascendant)) {
      SDK.els.kundliBar.innerHTML = '🪐 Chart synced: <strong>' + escapeHtml(k.ascendant || "-") + ' Lagna</strong> · Moon: <strong>' + escapeHtml(k.moon_sign || "-") + '</strong>' + (k.current_dasha && k.current_dasha.dasha_string ? ' · Dasha: <strong>' + escapeHtml(k.current_dasha.dasha_string) + '</strong>' : '');
      return;
    }
    SDK.els.kundliBar.innerHTML = '<form id="ac-kundli-mini" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">'
      + '<span style="font-weight:600;">Birth Details:</span>'
      + '<input type="text" id="ac-k-dob" placeholder="DD/MM/YYYY" value="' + escapeHtml(SDK.config.dob || "15/08/1995") + '" style="width:95px;padding:4px 6px;border:1px solid #cbd5e1;border-radius:6px;font-size:11.5px;">'
      + '<input type="text" id="ac-k-tob" placeholder="HH:MM" value="' + escapeHtml(SDK.config.tob || "10:30") + '" style="width:60px;padding:4px 6px;border:1px solid #cbd5e1;border-radius:6px;font-size:11.5px;">'
      + '<input type="text" id="ac-k-place" placeholder="City" value="' + escapeHtml(SDK.config.place || "New Delhi") + '" style="width:90px;padding:4px 6px;border:1px solid #cbd5e1;border-radius:6px;font-size:11.5px;">'
      + '<button type="submit" style="background:var(--astro-accent);color:#fff;border:none;border-radius:6px;padding:4px 10px;font-size:11.5px;font-weight:600;cursor:pointer;">Sync Kundli</button>'
      + '</form>';
    document.getElementById("ac-kundli-mini").onsubmit = async function (e) {
      e.preventDefault();
      try {
        var data = await apiFetch("/v1/kundli", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            external_user_id: getOrCreateUserId(),
            dob: document.getElementById("ac-k-dob").value.trim(),
            tob: document.getElementById("ac-k-tob").value.trim(),
            place: document.getElementById("ac-k-place").value.trim(),
            lat: SDK.config.lat,
            lon: SDK.config.lon,
            tz: SDK.config.tz,
            name: SDK.config.name || "",
            lang: SDK.config.lang === "hi" ? "hi" : "en"
          })
        });
        SDK.state.kundli = data.kundli;
        renderKundliBanner();
      } catch (err) {
        alert("Kundli Sync failed: " + err.message);
      }
    };
  }

  function appendMessageElement(role, htmlOrText, opts) {
    opts = opts || {};
    var div = document.createElement("div");
    div.className = "ac-msg " + role;
    var body = document.createElement("div");
    body.innerHTML = opts.rawHtml ? htmlOrText : renderMarkdownBasic(htmlOrText);
    div.appendChild(body);

    if (role === "assistant" && !opts.noTools) {
      var tools = document.createElement("div");
      tools.className = "ac-msg-tools";

      if (opts.audioUrl) {
        var aud = document.createElement("audio");
        aud.controls = true;
        aud.src = opts.audioUrl;
        aud.style.cssText = "width:100%;height:32px;margin-top:6px;";
        div.appendChild(aud);
      } else {
        var listenBtn = document.createElement("button");
        listenBtn.type = "button";
        listenBtn.className = "ac-tool-btn";
        listenBtn.textContent = "🔊 Listen";
        listenBtn.onclick = function () { triggerTtsRead(opts.messageId, opts.plainText || body.innerText, listenBtn, div); };
        tools.appendChild(listenBtn);
      }

      if (opts.lastUserPrompt) {
        var deepBtn = document.createElement("button");
        deepBtn.type = "button";
        deepBtn.className = "ac-tool-btn";
        deepBtn.textContent = "🔍 Deep Dive";
        deepBtn.onclick = function () { triggerDeepDive(opts.lastUserPrompt); };
        tools.appendChild(deepBtn);
      }
      div.appendChild(tools);
    }

    if (opts.ctaCards && opts.ctaCards.length) {
      opts.ctaCards.forEach(function (c) {
        var card = document.createElement("div");
        card.className = "ac-cta-card";
        card.innerHTML = '<div><div style="font-weight:700;font-size:12.5px;">' + escapeHtml(c.title) + '</div><div style="font-size:11px;color:#64748b;">' + escapeHtml(c.subtitle || "") + '</div></div>'
          + '<a href="' + escapeHtml(c.target_url) + '" target="_blank" rel="noopener">' + escapeHtml(c.cta_label) + '</a>';
        div.appendChild(card);
      });
    }

    if (opts.chips && opts.chips.length) {
      var chipsBox = document.createElement("div");
      chipsBox.className = "ac-chips";
      opts.chips.forEach(function (ch) {
        var cb = document.createElement("button");
        cb.type = "button";
        cb.className = "ac-chip";
        cb.textContent = ch;
        cb.onclick = function () { sendMessage(ch); };
        chipsBox.appendChild(cb);
      });
      div.appendChild(chipsBox);
    }

    SDK.els.messages.appendChild(div);
    SDK.els.messages.scrollTop = SDK.els.messages.scrollHeight;
    return { div: div, body: body };
  }

  async function triggerTtsRead(messageId, plainText, btn, parentDiv) {
    btn.textContent = "Synthesizing…";
    try {
      var data = await apiFetch("/v1/tts-read", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          external_user_id: getOrCreateUserId(),
          astrologer_slug: SDK.state.selectedAstrologer.slug,
          message_id: messageId || null,
          text: plainText,
          lang: SDK.config.lang === "hi" ? "hi" : "en"
        })
      });
      SDK.state.enduserCredits = data.enduser_credits;
      SDK.els.creditsPill.textContent = data.enduser_credits + " cr";
      var aud = document.createElement("audio");
      aud.controls = true;
      aud.autoplay = true;
      aud.src = data.audio_url;
      aud.style.cssText = "width:100%;height:32px;margin-top:6px;";
      parentDiv.appendChild(aud);
      btn.remove();
    } catch (err) {
      btn.textContent = "🔊 Listen";
      alert(err.message);
    }
  }

  async function triggerDeepDive(topicMessage) {
    if (SDK.state.isBusy) return;
    SDK.state.isBusy = true;
    var placeholder = appendMessageElement("assistant", "Preparing detailed planetary & Dasha analysis…", { noTools: true });
    try {
      var data = await apiFetch("/v1/elaborate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          external_user_id: getOrCreateUserId(),
          astrologer_slug: SDK.state.selectedAstrologer.slug,
          topic_message: topicMessage,
          lang: SDK.config.lang
        })
      });
      placeholder.div.remove();
      SDK.state.enduserCredits = data.enduser_credits;
      SDK.els.creditsPill.textContent = data.enduser_credits + " cr";
      appendMessageElement("assistant", data.reply, {
        messageId: data.message_id,
        plainText: data.reply,
        ctaCards: data.cta_cards
      });
    } catch (err) {
      placeholder.body.textContent = "Error: " + err.message;
    } finally {
      SDK.state.isBusy = false;
    }
  }

  async function sendMessage(text) {
    SDK.state.isBusy = true;
    SDK.els.sendBtn.disabled = true;
    appendMessageElement("user", text);
    var assistantHolder = appendMessageElement("assistant", "Reading your chart…", { noTools: true });
    var accText = "";

    try {
      var res = await fetch(SDK.config.baseUrl + "/v1/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json", "x-api-key": SDK.config.apiKey },
        body: JSON.stringify({
          external_user_id: getOrCreateUserId(),
          astrologer_slug: SDK.state.selectedAstrologer.slug,
          message: text,
          lang: SDK.config.lang
        })
      });
      if (!res.ok) {
        var ej = await res.json().catch(function () { return {}; });
        throw new Error((ej.detail && ej.detail.error) || ("HTTP " + res.status));
      }

      var reader = res.body.getReader();
      var decoder = new TextDecoder();
      var buffer = "";
      var finalData = null;

      while (true) {
        var step = await reader.read();
        if (step.done) break;
        buffer += decoder.decode(step.value, { stream: true });
        var events = buffer.split("\n\n");
        buffer = events.pop() || "";
        events.forEach(function (block) {
          var evMatch = block.match(/event:\s*(\S+)/);
          var dataMatch = block.match(/data:\s*(.*)/s);
          if (!evMatch || !dataMatch) return;
          var ev = evMatch[1];
          var payload = JSON.parse(dataMatch[1]);
          if (ev === "delta" && payload.text) {
            accText += payload.text;
            assistantHolder.body.innerHTML = renderMarkdownBasic(accText);
            SDK.els.messages.scrollTop = SDK.els.messages.scrollHeight;
          } else if (ev === "done") {
            finalData = payload;
          } else if (ev === "error") {
            throw new Error(payload.error || "Stream failed");
          }
        });
      }

      assistantHolder.div.remove();
      if (finalData) {
        SDK.state.enduserCredits = finalData.enduser_credits;
        SDK.els.creditsPill.textContent = finalData.enduser_credits + " cr";
        appendMessageElement("assistant", finalData.reply, {
          messageId: finalData.message_id,
          plainText: finalData.reply,
          chips: finalData.quick_chips,
          ctaCards: finalData.cta_cards,
          lastUserPrompt: text
        });
      }
    } catch (err) {
      assistantHolder.body.innerHTML = '<span style="color:#b91c1c;">' + escapeHtml(err.message) + "</span>";
    } finally {
      SDK.state.isBusy = false;
      SDK.els.sendBtn.disabled = false;
    }
  }

  async function toggleMicRecording() {
    if (SDK.state.recording && SDK.state.mediaRecorder) {
      SDK.state.mediaRecorder.stop();
      SDK.state.recording = false;
      SDK.els.micBtn.classList.remove("rec");
      return;
    }
    try {
      var stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      SDK.state.audioChunks = [];
      var mr = new MediaRecorder(stream);
      SDK.state.mediaRecorder = mr;
      SDK.state.recording = true;
      SDK.els.micBtn.classList.add("rec");
      mr.ondataavailable = function (e) { if (e.data.size > 0) SDK.state.audioChunks.push(e.data); };
      mr.onstop = async function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        var mime = (mr.mimeType || "audio/webm").split(";")[0];
        var ext = mime.indexOf("mp4") !== -1 ? "mp4" : "webm";
        var blob = new Blob(SDK.state.audioChunks, { type: mime });
        var fd = new FormData();
        fd.append("audio", blob, "voice." + ext);
        fd.append("external_user_id", getOrCreateUserId());
        fd.append("astrologer_slug", SDK.state.selectedAstrologer.slug);
        fd.append("lang", SDK.config.lang);
        var pending = appendMessageElement("assistant", "Listening & preparing spoken Vedic guidance…", { noTools: true });
        try {
          var data = await apiFetch("/v1/voice", { method: "POST", body: fd });
          pending.div.remove();
          appendMessageElement("user", "🎤 " + data.transcription);
          SDK.state.enduserCredits = data.enduser_credits;
          SDK.els.creditsPill.textContent = data.enduser_credits + " cr";
          appendMessageElement("assistant", data.reply, {
            messageId: data.message_id,
            plainText: data.reply,
            audioUrl: data.audio_url,
            ctaCards: data.cta_cards
          });
        } catch (err) {
          pending.body.textContent = "Voice error: " + err.message;
        }
      };
      mr.start();
    } catch (err) {
      alert("Microphone permission needed for Voice Consultation.");
    }
  }

  async function resetActiveChat() {
    if (!SDK.state.selectedAstrologer) return;
    await apiFetch("/v1/reset-chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        external_user_id: getOrCreateUserId(),
        astrologer_slug: SDK.state.selectedAstrologer.slug
      })
    });
    SDK.els.messages.innerHTML = "";
    appendMessageElement("assistant", "Namaste! I am " + SDK.state.selectedAstrologer.name + ". Share what is on your mind today.", { noTools: true });
  }

  SDK.open = async function (astrologerSlug) {
    ensureDrawer();
    var targetSlug = astrologerSlug || (SDK.state.astrologers[0] && SDK.state.astrologers[0].slug) || "";
    var data = await apiFetch(
      "/v1/init?external_user_id=" + encodeURIComponent(getOrCreateUserId())
      + "&astrologer_slug=" + encodeURIComponent(targetSlug)
      + "&lang=" + encodeURIComponent(SDK.config.lang)
    );
    SDK.state.selectedAstrologer = data.selected_astrologer;
    SDK.state.kundli = data.kundli;
    SDK.state.history = data.history || [];
    SDK.state.enduserCredits = data.enduser_credits || 0;
    SDK.state.enforceEnduserCredits = !!data.enforce_enduser_credits;

    if (SDK.state.selectedAstrologer) {
      SDK.els.icon.textContent = SDK.state.selectedAstrologer.icon_url || "✨";
      SDK.els.name.textContent = SDK.state.selectedAstrologer.name;
      SDK.els.title.textContent = SDK.state.selectedAstrologer.title;
    }
    SDK.els.creditsPill.style.display = SDK.state.enforceEnduserCredits ? "" : "none";
    SDK.els.creditsPill.textContent = SDK.state.enduserCredits + " cr";
    SDK.els.langBtn.textContent = SDK.config.lang.toUpperCase();
    renderKundliBanner();

    SDK.els.messages.innerHTML = "";
    if (!SDK.state.history.length && SDK.state.selectedAstrologer) {
      appendMessageElement("assistant", "Namaste! I am " + SDK.state.selectedAstrologer.name + ". How may I guide you today?", { noTools: true });
    } else {
      SDK.state.history.forEach(function (m) {
        appendMessageElement(m.role, m.content, {
          messageId: m.id,
          plainText: m.content,
          audioUrl: m.meta && m.meta.audio_url,
          chips: (m.meta && m.meta.quick_chips) || [],
          ctaCards: (m.meta && m.meta.cta_cards) || []
        });
      });
    }
    SDK.els.backdrop.classList.add("open");
    SDK.state.isOpen = true;
  };

  SDK.close = function () {
    if (SDK.els.backdrop) SDK.els.backdrop.classList.remove("open");
    SDK.state.isOpen = false;
  };

  SDK.init = async function (customConfig) {
    SDK.config = Object.assign({}, SDK.config, detectScriptConfig(), customConfig || {});
    if (!SDK.config.apiKey) return;
    injectStyles();
    var res = await apiFetch("/v1/astrologers");
    SDK.state.brandName = res.brand_name || SDK.state.brandName;
    SDK.state.enforceEnduserCredits = !!res.enforce_enduser_credits;
    SDK.state.astrologers = res.astrologers || [];
    if (res.theme_color) {
      SDK.config.themeColor = res.theme_color;
      document.documentElement.style.setProperty("--astro-accent", res.theme_color);
    }
    renderDirectoryContainers();

    if (SDK.config.floating && !document.getElementById("ac-floating-fab")) {
      var fab = document.createElement("button");
      fab.id = "ac-floating-fab";
      fab.className = "ac-fab";
      fab.textContent = "✨ Consult Astrologer";
      fab.onclick = function () { SDK.open(SDK.config.floatingAstrologer); };
      document.body.appendChild(fab);
    }
  };

  window.AstroChat = SDK;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { SDK.init(); });
  } else {
    SDK.init();
  }
})(window, document);
