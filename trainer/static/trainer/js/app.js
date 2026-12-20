(() => {
  "use strict";

  const STORAGE_KEY = "cp_trainer_state_v1";

  const bodyDataset = document.body ? document.body.dataset : {};
  const DEFAULT_RATING = parseInt(bodyDataset.defaultRating || "800", 10);
  const ELO_K = parseInt(bodyDataset.eloK || "32", 10);
  const IS_AUTHENTICATED = bodyDataset.authenticated === "1";

  let hintsUsedOnActive = 0;
  let serverPackProgress = {};
  const feedbackTimers = new WeakMap();

  function getCsrfToken() {
    return document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  }

  function flashButtonFeedback(button, message) {
    if (!button.dataset.origLabel) {
      button.dataset.origLabel = button.textContent || "";
    }
    clearTimeout(feedbackTimers.get(button));
    button.textContent = message;
    feedbackTimers.set(
      button,
      setTimeout(() => {
        button.textContent = button.dataset.origLabel || "";
      }, 1800)
    );
  }

  function legacyCopy(text) {
    const previousFocus = document.activeElement;
    const field = Object.assign(document.createElement("textarea"), { value: text });
    field.setAttribute("readonly", "");
    field.style.cssText = "position:fixed;inset-block-start:0;opacity:0;pointer-events:none";
    document.body.append(field);
    field.focus({ preventScroll: true });
    field.select();
    field.setSelectionRange(0, text.length);
    try {
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      field.remove();
      if (previousFocus && typeof previousFocus.focus === "function") {
        previousFocus.focus({ preventScroll: true });
      }
    }
  }

  async function copyText(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch {
        return legacyCopy(text);
      }
    }
    return legacyCopy(text);
  }

  function loadState() {
    const empty = {
      rating: DEFAULT_RATING,
      totalSolved: 0,
      seenSourceIds: [],
      puzzleHistory: {},
      packProgress: {},
    };
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return empty;
      const parsed = JSON.parse(raw);
      return { ...empty, ...parsed };
    } catch {
      return empty;
    }
  }

  function saveState(state) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {
      // Ignore quota errors in private browsing
    }
  }

  function summarizeLocalImportableState() {
    let raw = null;
    try {
      raw = localStorage.getItem(STORAGE_KEY);
    } catch {
      return null;
    }
    if (!raw) return null;
    const state = loadState();
    const completedCount = Object.values(state.puzzleHistory || {}).filter(
      (item) => item && ["solved", "failed", "revealed"].includes(item.outcomeKind)
    ).length;
    const solved = Number(state.totalSolved || 0);
    const rating = Number(state.rating || DEFAULT_RATING);
    const seenCount = Array.isArray(state.seenSourceIds) ? state.seenSourceIds.length : 0;
    if (solved <= 0 && rating === DEFAULT_RATING && completedCount === 0 && seenCount === 0) {
      return null;
    }
    return {
      state,
      rating,
      totalSolved: solved,
      completedCount,
      seenCount,
    };
  }

  function hydrateLocalImportBoxes(root = document) {
    if (!IS_AUTHENTICATED) return;
    const containers = root.querySelectorAll
      ? root.querySelectorAll('[data-local-import-container="1"]')
      : [];
    if (!containers.length) return;
    const info = summarizeLocalImportableState();
    containers.forEach((box) => {
      if (!info) {
        box.hidden = true;
        return;
      }
      const summaryEl = box.querySelector('[data-import-summary="1"]');
      if (summaryEl) {
        const puzzleWord = info.completedCount === 1 ? "puzzle" : "puzzles";
        summaryEl.textContent =
          `Saved in this browser: Elo ${info.rating} · ${info.totalSolved} solved` +
          ` · ${info.completedCount} recorded ${puzzleWord}.`;
      }
      box.hidden = false;
    });
  }

  function syncHeaderStats() {
    if (IS_AUTHENTICATED) return;
    const state = loadState();
    const navRating = document.getElementById("nav-rating-val");
    const dlgRating = document.getElementById("dlg-rating-val");
    const dlgSolved = document.getElementById("dlg-solved-val");
    if (navRating) navRating.textContent = String(state.rating);
    if (dlgRating) dlgRating.textContent = String(state.rating);
    if (dlgSolved) dlgSolved.textContent = String(state.totalSolved);

    const ratingInput = document.getElementById("filter-player-rating");
    if (ratingInput) ratingInput.value = String(state.rating);
    const excludeInput = document.getElementById("filter-exclude-ids");
    if (excludeInput) excludeInput.value = JSON.stringify(state.seenSourceIds || []);
  }

  function renderHistoryList() {
    if (IS_AUTHENTICATED) return;
    const list = document.getElementById("history-list");
    if (!list) return;
    const state = loadState();
    const entries = Object.entries(state.puzzleHistory || {}).sort(
      (a, b) => (b[1].timestamp || 0) - (a[1].timestamp || 0)
    );
    list.textContent = "";
    if (!entries.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = "No puzzles completed on this device yet.";
      list.appendChild(li);
      return;
    }
    for (const [puzzleId, item] of entries.slice(0, 30)) {
      const li = document.createElement("li");
      li.className = "history-item";
      const link = document.createElement("a");
      link.href = `/p/${puzzleId}`;
      const label = item.resolution?.platformLabel || `Puzzle ${puzzleId}`;
      link.textContent = `${label} · ${puzzleId}`;
      const status = document.createElement("span");
      status.className = "muted";
      const outcomeText =
        item.outcomeKind === "solved"
          ? `Solved (${item.attemptNumber || 1}t)`
          : item.outcomeKind === "revealed"
            ? "Revealed"
            : item.outcomeKind === "failed"
              ? "3/3 Used"
              : "In progress";
      status.textContent = outcomeText;
      li.appendChild(link);
      li.appendChild(status);
      list.appendChild(li);
    }
  }

  function renderMath(root = document.body) {
    if (!root || typeof window.renderMathInElement !== "function") return;
    try {
      window.renderMathInElement(root, {
        delimiters: [
          { left: "$$$$$$", right: "$$$$$$", display: true },
          { left: "$$$", right: "$$$", display: false },
          { left: "$$", right: "$$", display: true },
          { left: "\\(", right: "\\)", display: false },
          { left: "\\[", right: "\\]", display: true },
        ],
        ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code", "option"],
        throwOnError: false,
      });
    } catch {
      // Ignore KaTeX edge-case parse failures gracefully
    }
  }

  function computeEloDelta(playerRating, puzzleRating, outcomeKind, attemptNumber, hintsUsed) {
    let score = 0.0;
    if (outcomeKind === "solved") {
      const baseByAttempt = { 1: 1.0, 2: 0.75, 3: 0.5 };
      score = (baseByAttempt[attemptNumber] ?? 0.5) - 0.15 * (hintsUsed || 0);
      score = Math.max(0.1, score);
    }
    const expected = 1 / (1 + Math.pow(10, (puzzleRating - playerRating) / 400));
    return Math.round(ELO_K * (score - expected));
  }

  function recordSeenSourceId(sourceId) {
    if (IS_AUTHENTICATED || !sourceId) return;
    const state = loadState();
    const numericId = parseInt(sourceId, 10);
    if (!Number.isFinite(numericId)) return;
    if (!state.seenSourceIds.includes(numericId)) {
      state.seenSourceIds.push(numericId);
      if (state.seenSourceIds.length > 500) {
        state.seenSourceIds = state.seenSourceIds.slice(-500);
      }
      saveState(state);
      syncHeaderStats();
    }
  }

  function ensureHistoryEntry(state, puzzleId) {
    if (!state.puzzleHistory[puzzleId]) {
      state.puzzleHistory[puzzleId] = {
        turns: [],
        hints: [],
        outcomeKind: null,
        attemptNumber: 0,
        resolution: null,
        isRated: false,
        eloDelta: 0,
        scored: false,
        reported: false,
        timestamp: Date.now(),
      };
    }
    return state.puzzleHistory[puzzleId];
  }

  function syncHintButtonState() {
    const hintBtn = document.getElementById("hint-btn");
    if (!hintBtn) return;
    const nextHint = hintsUsedOnActive + 1;
    if (nextHint > 2) {
      hintBtn.disabled = true;
      hintBtn.textContent = "All Hints Used";
    } else {
      hintBtn.disabled = false;
      hintBtn.dataset.nextHint = String(nextHint);
      hintBtn.textContent = `Hint (${nextHint}/2)`;
    }
  }

  function initServerPackProgress() {
    if (!IS_AUTHENTICATED) return;
    const packRoot = document.getElementById("pack-runner-root");
    if (!packRoot) return;
    try {
      serverPackProgress = JSON.parse(packRoot.dataset.serverPackProgress || "{}");
    } catch {
      serverPackProgress = {};
    }
  }

  function configurePackNextButton(resEl) {
    const packRoot = document.getElementById("pack-runner-root");
    if (!packRoot) return;
    const code = packRoot.dataset.packCode;
    const idx = parseInt(packRoot.dataset.packIndex || "0", 10);
    const total = parseInt(packRoot.dataset.packTotal || "1", 10);
    const nextBtn = resEl.querySelector("#next-puzzle-btn");
    if (nextBtn) {
      if (idx + 1 < total) {
        nextBtn.textContent = `Next in Pack (${idx + 2}/${total}) →`;
        nextBtn.dataset.packNextUrl = `/pack/${code}?i=${idx + 1}`;
      } else {
        nextBtn.textContent = "View Pack Summary";
        nextBtn.dataset.packShowSummary = "1";
      }
    }
  }

  function handleResolutionMounted(resEl) {
    const puzzleId = resEl.dataset.puzzleId;
    if (!puzzleId) return;
    const outcomeKind = resEl.dataset.outcomeKind || "revealed";
    const attemptNumber = parseInt(resEl.dataset.attemptNumber || "0", 10);
    const isRated = resEl.dataset.isRated === "1";

    // Remove composer on reveal so player can't keep submitting
    const composer = document.getElementById("composer-block");
    if (composer) composer.innerHTML = "";
    const turnBadge = document.getElementById("turn-badge");
    if (turnBadge) turnBadge.textContent = "Finished";

    configurePackNextButton(resEl);

    if (IS_AUTHENTICATED) {
      const packRoot = document.getElementById("pack-runner-root");
      if (packRoot && !serverPackProgress[puzzleId]) {
        serverPackProgress[puzzleId] = {
          outcomeKind,
          attemptNumber: attemptNumber || 3,
        };
      }
      updatePackUi();
      return;
    }

    const normDiff = parseInt(resEl.dataset.normDifficulty || "1200", 10);
    const takeaway = resEl.querySelector("[data-takeaway-text]")?.textContent || "";
    const topics = Array.from(resEl.querySelectorAll(".topic-chip")).map((el) => el.textContent);

    const state = loadState();
    const entry = ensureHistoryEntry(state, puzzleId);
    entry.outcomeKind = outcomeKind;
    entry.attemptNumber = attemptNumber;
    entry.isRated = isRated;
    entry.timestamp = Date.now();
    entry.resolution = {
      takeaway,
      originalUrl: resEl.dataset.originalUrl || "",
      platformLabel: resEl.dataset.platformLabel || "",
      normDifficulty: normDiff,
      topics,
    };

    if (!entry.scored) {
      entry.scored = true;
      if (outcomeKind === "solved") {
        state.totalSolved = (state.totalSolved || 0) + 1;
      }
      if (isRated) {
        const delta = computeEloDelta(
          state.rating,
          normDiff,
          outcomeKind,
          attemptNumber,
          entry.hints.length
        );
        const prev = state.rating;
        const next = Math.max(DEFAULT_RATING, prev + delta);
        entry.eloDelta = next - prev;
        state.rating = next;
      }
    }

    const deltaBadge = resEl.querySelector("#rating-delta-badge");
    if (deltaBadge) {
      if (isRated) {
        const d = entry.eloDelta || 0;
        deltaBadge.textContent = d >= 0 ? `+${d} Elo` : `${d} Elo`;
        deltaBadge.classList.add(d >= 0 ? "delta-pos" : "delta-neg");
      } else {
        deltaBadge.textContent = "Unrated";
      }
    }

    const packRoot = document.getElementById("pack-runner-root");
    if (packRoot) {
      const code = packRoot.dataset.packCode;
      if (!state.packProgress[code]) state.packProgress[code] = {};
      if (!state.packProgress[code][puzzleId]) {
        state.packProgress[code][puzzleId] = {
          outcomeKind,
          attemptNumber: attemptNumber || 3,
        };
      }
    }

    saveState(state);
    syncHeaderStats();
    updatePackUi();
  }

  function updatePackUi() {
    const packRoot = document.getElementById("pack-runner-root");
    if (!packRoot) return;
    const code = packRoot.dataset.packCode;
    const title = packRoot.dataset.packTitle || "Club Pack";
    const puzzles = JSON.parse(packRoot.dataset.packPuzzles || "[]");
    const progress = IS_AUTHENTICATED
      ? serverPackProgress || {}
      : loadState().packProgress[code] || {};

    let solvedCount = 0;
    let completedCount = 0;
    let totalAttempts = 0;
    const squares = [];

    puzzles.forEach((p, idx) => {
      const dot = document.querySelector(`.pack-dot[data-pack-slot="${idx}"]`);
      const rec = progress[p.id];
      if (rec) {
        completedCount += 1;
        if (rec.outcomeKind === "solved") {
          solvedCount += 1;
          totalAttempts += rec.attemptNumber || 1;
          squares.push("🟩");
          if (dot) dot.classList.add("is-solved");
        } else {
          squares.push("🟨");
          if (dot) dot.classList.add("is-missed");
        }
      } else {
        squares.push("⬜");
      }
    });

    const summaryCard = document.getElementById("pack-summary-card");
    if (summaryCard && completedCount === puzzles.length && puzzles.length > 0) {
      const avg = solvedCount > 0 ? (totalAttempts / solvedCount).toFixed(1) : "—";
      const summaryText = `${title} — ${solvedCount}/${puzzles.length} Solved · ${avg} avg attempts\n${squares.join("")}`;
      const lineEl = document.getElementById("pack-summary-line");
      const preEl = document.getElementById("pack-summary-emoji");
      if (lineEl) lineEl.textContent = `${solvedCount}/${puzzles.length} solved (avg ${avg} attempts).`;
      if (preEl) preEl.textContent = summaryText;
      summaryCard.hidden = false;
    }
  }

  function resumeFirstUnsolvedPackSlotIfDefaultUrl() {
    if (IS_AUTHENTICATED) return;
    const packRoot = document.getElementById("pack-runner-root");
    if (!packRoot) return;
    const params = new URLSearchParams(window.location.search);
    if (params.has("i")) return;
    const code = packRoot.dataset.packCode;
    const puzzles = JSON.parse(packRoot.dataset.packPuzzles || "[]");
    const state = loadState();
    const progress = state.packProgress[code] || {};
    const firstIncomplete = puzzles.findIndex((p) => !progress[p.id]);
    if (firstIncomplete > 0) {
      window.location.replace(`/pack/${code}?i=${firstIncomplete}`);
    }
  }

  function restoreSavedSharedPuzzleIfPresent() {
    if (IS_AUTHENTICATED) return;
    const stage = document.querySelector('[data-shared-puzzle="1"]');
    if (!stage) return;
    const puzzleId = stage.dataset.sharedPuzzleId;
    if (!puzzleId) return;
    const state = loadState();
    const entry = state.puzzleHistory[puzzleId];
    if (!entry) return;
    const hasProgress =
      (entry.turns && entry.turns.length > 0) ||
      (entry.hints && entry.hints.length > 0) ||
      Boolean(entry.resolution);
    if (!hasProgress) return;

    const banner = document.getElementById("restored-history-banner");
    if (banner) banner.hidden = false;

    const hintsArea = document.getElementById("hints-area");
    if (hintsArea && entry.hints) {
      hintsUsedOnActive = entry.hints.length;
      entry.hints.forEach((text, i) => {
        const div = document.createElement("div");
        div.className = "hint-card";
        div.dataset.hintIndex = String(i + 1);
        const lbl = document.createElement("span");
        lbl.className = "hint-label";
        lbl.textContent = `Hint ${i + 1} of 2`;
        const p = document.createElement("p");
        p.textContent = text;
        div.appendChild(lbl);
        div.appendChild(p);
        hintsArea.appendChild(div);
      });
      syncHintButtonState();
    }

    const thread = document.getElementById("coaching-thread");
    if (thread && entry.turns) {
      entry.turns.forEach((t, idx) => {
        const turnNum = t.attempt || idx + 1;
        const wrap = document.createElement("div");
        wrap.className = "turn-entry";
        wrap.setAttribute("data-turn-attempt", String(turnNum));
        wrap.setAttribute("data-turn-status", t.status || "partial");
        wrap.setAttribute("data-turn-user", t.user || "");
        wrap.setAttribute("data-turn-coach", t.coach || "");

        const uDiv = document.createElement("div");
        uDiv.className = "bubble bubble-user";
        const uTag = document.createElement("span");
        uTag.className = "bubble-tag";
        uTag.textContent = `You · Turn ${turnNum}`;
        const uP = document.createElement("p");
        uP.textContent = t.user || "";
        uDiv.appendChild(uTag);
        uDiv.appendChild(uP);

        const cDiv = document.createElement("div");
        cDiv.className = `bubble bubble-coach status-${t.status || "partial"}`;
        const cTag = document.createElement("span");
        cTag.className = "bubble-tag";
        cTag.textContent = `Coach · ${t.status === "solved" ? "Solved!" : "Feedback"}`;
        const cP = document.createElement("p");
        cP.textContent = t.coach || "";
        cDiv.appendChild(cTag);
        cDiv.appendChild(cP);

        wrap.appendChild(uDiv);
        wrap.appendChild(cDiv);
        thread.appendChild(wrap);
      });
    }

    if (entry.resolution) {
      const composer = document.getElementById("composer-block");
      if (composer) composer.innerHTML = "";
      const turnBadge = document.getElementById("turn-badge");
      if (turnBadge) turnBadge.textContent = "Finished";

      const slot = document.getElementById("resolution-slot");
      if (slot) {
        const sec = document.createElement("section");
        sec.className = `resolution-card outcome-${entry.outcomeKind || "revealed"}`;

        const hdr = document.createElement("header");
        hdr.className = "resolution-header";
        const strong = document.createElement("strong");
        strong.className = "outcome-title";
        strong.textContent =
          entry.outcomeKind === "solved"
            ? `Solved in ${entry.attemptNumber || 1} attempt${entry.attemptNumber === 1 ? "" : "s"}`
            : entry.outcomeKind === "failed"
              ? "Round complete — solution revealed"
              : "Solution Revealed";
        const plat = document.createElement("span");
        plat.className = "badge badge-platform";
        plat.textContent = entry.resolution.platformLabel || "";
        hdr.appendChild(strong);
        hdr.appendChild(plat);
        sec.appendChild(hdr);

        const tk = document.createElement("div");
        tk.className = "takeaway-box";
        const h3 = document.createElement("h3");
        h3.textContent = "Solution Idea";
        const tp = document.createElement("p");
        tp.textContent = entry.resolution.takeaway || "";
        tk.appendChild(h3);
        tk.appendChild(tp);
        sec.appendChild(tk);

        const row = document.createElement("div");
        row.className = "action-row";
        const packRoot = document.getElementById("pack-runner-root");
        if (packRoot) {
          const code = packRoot.dataset.packCode;
          const idx = parseInt(packRoot.dataset.packIndex || "0", 10);
          const total = parseInt(packRoot.dataset.packTotal || "1", 10);
          const nextBtn = document.createElement("button");
          nextBtn.type = "button";
          nextBtn.className = "btn-primary";
          nextBtn.id = "next-puzzle-btn";
          if (idx + 1 < total) {
            nextBtn.textContent = `Next in Pack (${idx + 2}/${total}) →`;
            nextBtn.dataset.packNextUrl = `/pack/${code}?i=${idx + 1}`;
          } else {
            nextBtn.textContent = "View Pack Summary";
            nextBtn.dataset.packShowSummary = "1";
          }
          row.appendChild(nextBtn);
        }
        const shareBtn = document.createElement("button");
        shareBtn.type = "button";
        shareBtn.className = "btn-secondary";
        shareBtn.setAttribute("data-share-path", `/p/${puzzleId}`);
        shareBtn.textContent = "Share Puzzle";
        row.appendChild(shareBtn);
        if (entry.resolution.originalUrl) {
          const a = document.createElement("a");
          a.className = "btn-ghost";
          a.href = entry.resolution.originalUrl;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = "Original Problem ↗";
          row.appendChild(a);
        }
        if (row.children.length > 0) sec.appendChild(row);

        slot.innerHTML = "";
        slot.appendChild(sec);
        renderMath(slot);
      }
    } else if (entry.turns && entry.turns.length > 0) {
      const nextTurn = Math.min(entry.turns.length + 1, 3);
      const turnInput = document.getElementById("attempt-number-input");
      const histInput = document.getElementById("attempt-history-input");
      const turnBadge = document.getElementById("turn-badge");
      if (turnInput) turnInput.value = String(nextTurn);
      if (histInput) histInput.value = JSON.stringify(entry.turns);
      if (turnBadge) turnBadge.textContent = `Turn ${nextTurn} of 3`;
    }
  }

  function setupFilterControls() {
    const modeInput = document.getElementById("filter-mode-input");
    const practiceBox = document.getElementById("practice-only-filters");

    function bindCustomRangeToggle(selectId, rowId) {
      const select = document.getElementById(selectId);
      const row = document.getElementById(rowId);
      if (!select || !row) return;
      const sync = () => {
        row.hidden = select.value !== "custom";
      };
      select.addEventListener("change", sync);
      sync();
    }

    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.mode || "rated";
        if (modeInput) modeInput.value = mode;
        document.querySelectorAll(".mode-btn").forEach((other) => {
          const active = other === btn;
          other.classList.toggle("is-active", active);
          other.setAttribute("aria-pressed", active ? "true" : "false");
        });
        if (practiceBox) practiceBox.hidden = mode !== "practice";
      });
    });

    bindCustomRangeToggle("filter-band", "custom-range-row");
    bindCustomRangeToggle("pack-band", "pack-custom-range-row");

    const playForm = document.getElementById("play-filter-form");
    if (playForm) {
      playForm.addEventListener("htmx:configRequest", (evt) => {
        if (IS_AUTHENTICATED) return;
        const state = loadState();
        syncHeaderStats();
        evt.detail.parameters.player_rating = String(state.rating);
        evt.detail.parameters.exclude_source_ids = JSON.stringify(state.seenSourceIds || []);
      });
    }
  }

  function setupPackTopicPicker() {
    const picker = document.getElementById("pack-topic-picker");
    if (!picker) return;
    const summaryEl = document.getElementById("pack-topics-summary");
    const clearBtn = document.getElementById("pack-topics-clear");

    function syncSummary() {
      const checked = Array.from(picker.querySelectorAll('input[name="topics"]:checked')).map(
        (el) => el.value
      );
      if (clearBtn) clearBtn.hidden = checked.length === 0;
      if (!summaryEl) return;
      if (checked.length === 0) {
        summaryEl.textContent = "Random (all topics)";
      } else if (checked.length <= 3) {
        summaryEl.textContent = `${checked.length} selected: ${checked.join(", ")}`;
      } else {
        summaryEl.textContent = `${checked.length} selected: ${checked.slice(0, 2).join(", ")}, +${checked.length - 2} more`;
      }
    }

    picker.addEventListener("change", syncSummary);
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        picker.querySelectorAll('input[name="topics"]:checked').forEach((el) => {
          el.checked = false;
        });
        syncSummary();
      });
    }
    const packForm = document.getElementById("pack-builder-form");
    if (packForm) {
      packForm.addEventListener("reset", () => queueMicrotask(syncSummary));
    }
    syncSummary();
  }

  async function handleLocalImportClick(btn) {
    const info = summarizeLocalImportableState();
    const box = btn.closest('[data-local-import-container="1"]');
    const statusEl = box?.querySelector('[data-import-status="1"]');
    if (!info) {
      if (box) box.hidden = true;
      return;
    }

    btn.disabled = true;
    if (statusEl) statusEl.textContent = "Importing local progress…";

    try {
      const resp = await fetch("/api/me/import-local", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCsrfToken(),
        },
        body: JSON.stringify(info.state),
      });
      const contentType = resp.headers.get("content-type") || "";
      if (!resp.ok || !contentType.includes("application/json")) {
        if (statusEl) statusEl.textContent = "Import failed—please log in again and retry.";
        btn.disabled = false;
        return;
      }
      const data = await resp.json();
      if (!data || data.ok !== true) {
        if (statusEl) statusEl.textContent = data?.error || "Import failed.";
        btn.disabled = false;
        return;
      }

      try {
        localStorage.removeItem(STORAGE_KEY);
      } catch {
        // Ignore storage errors
      }

      const navRating = document.getElementById("nav-rating-val");
      if (navRating && data.elo_rating != null) navRating.textContent = String(data.elo_rating);
      const settingsElo = document.getElementById("settings-elo-val");
      if (settingsElo && data.elo_rating != null) settingsElo.textContent = String(data.elo_rating);
      const settingsSolved = document.getElementById("settings-solved-val");
      if (settingsSolved && data.total_solved != null) {
        settingsSolved.textContent = String(data.total_solved);
      }

      document
        .querySelectorAll('[data-local-import-container="1"]')
        .forEach((el) => {
          el.hidden = true;
        });

      const dialog = document.getElementById("history-dialog");
      if (dialog && dialog.open && window.htmx) {
        window.htmx.ajax("GET", "/api/me/history", {
          target: "#history-dialog-body",
          swap: "innerHTML",
        });
      }
    } catch {
      if (statusEl) statusEl.textContent = "Network error while importing. Local data was kept.";
      btn.disabled = false;
    }
  }

  function setupDialogAndGlobalClicks() {
    const dialog = document.getElementById("history-dialog");
    const openBtn = document.getElementById("open-history-btn");
    if (openBtn && dialog) {
      openBtn.addEventListener("click", () => {
        if (IS_AUTHENTICATED) {
          dialog.showModal();
          if (window.htmx) {
            window.htmx.ajax("GET", "/api/me/history", {
              target: "#history-dialog-body",
              swap: "innerHTML",
            });
          }
        } else {
          syncHeaderStats();
          renderHistoryList();
          dialog.showModal();
        }
      });
    }

    // Light-dismiss fallback for Safari when closedBy is unsupported (Modern Web Guidance)
    if (dialog && !("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e)) dialog.close();
      });
    }

    const resetRatingBtn = document.getElementById("reset-rating-btn");
    if (resetRatingBtn && !IS_AUTHENTICATED) {
      resetRatingBtn.addEventListener("click", () => {
        const state = loadState();
        state.rating = DEFAULT_RATING;
        saveState(state);
        syncHeaderStats();
      });
    }

    const clearSeenBtn = document.getElementById("clear-seen-btn");
    if (clearSeenBtn && !IS_AUTHENTICATED) {
      clearSeenBtn.addEventListener("click", () => {
        const state = loadState();
        state.seenSourceIds = [];
        saveState(state);
        syncHeaderStats();
      });
    }

    // Inject active hint count on attempt & reveal HTMX requests so OOB swaps never drop it
    document.body.addEventListener("htmx:configRequest", (evt) => {
      const path = evt.detail?.path || "";
      if (path.startsWith("/api/puzzles/") && (path.endsWith("/attempt") || path.endsWith("/reveal"))) {
        evt.detail.parameters.hints_used = String(hintsUsedOnActive);
      }
    });

    document.body.addEventListener("click", async (evt) => {
      const target = evt.target;
      if (!(target instanceof Element)) return;

      const importBtn = target.closest('[data-import-local-btn="1"]');
      if (importBtn) {
        await handleLocalImportClick(importBtn);
        return;
      }

      const discardBtn = target.closest('[data-discard-local-btn="1"]');
      if (discardBtn) {
        try {
          localStorage.removeItem(STORAGE_KEY);
        } catch {
          // Ignore storage errors
        }
        document
          .querySelectorAll('[data-local-import-container="1"]')
          .forEach((el) => {
            el.hidden = true;
          });
        return;
      }

      const shareBtn = target.closest("[data-share-path]");
      if (shareBtn) {
        const sharePath = shareBtn.getAttribute("data-share-path") || "";
        if (!sharePath) return;
        const fullUrl = new URL(sharePath, window.location.origin).toString();
        if (typeof navigator.share === "function") {
          try {
            await navigator.share({ title: "CP Trainer", url: fullUrl });
            return;
          } catch (err) {
            if (err && err.name === "AbortError") {
              return;
            }
            // Fall through to clipboard copy if Web Share is unavailable or rejected
          }
        }
        const copied = await copyText(fullUrl);
        if (copied) {
          flashButtonFeedback(shareBtn, "Copied link!");
        } else {
          flashButtonFeedback(shareBtn, "Copy failed");
          if (typeof window.prompt === "function") {
            window.prompt("Copy puzzle link:", fullUrl);
          }
        }
        return;
      }

      const nextBtn = target.closest("#next-puzzle-btn");
      if (nextBtn) {
        if (nextBtn.dataset.packNextUrl) {
          window.location.href = nextBtn.dataset.packNextUrl;
          return;
        }
        if (nextBtn.dataset.packShowSummary) {
          const summary = document.getElementById("pack-summary-card");
          if (summary) {
            summary.hidden = false;
            summary.scrollIntoView({ behavior: "smooth" });
          }
          return;
        }
        const drawBtn = document.getElementById("draw-puzzle-btn");
        if (drawBtn) {
          drawBtn.click();
        } else {
          window.location.href = "/";
        }
        return;
      }

      const replayBtn = target.closest("#replay-fresh-btn");
      if (replayBtn && replayBtn.tagName === "BUTTON") {
        if (IS_AUTHENTICATED) {
          const url = new URL(window.location.href);
          url.searchParams.set("fresh", "1");
          window.location.href = url.toString();
          return;
        }
        const stage = document.querySelector('[data-shared-puzzle="1"]');
        const pid = stage?.dataset.sharedPuzzleId;
        if (pid) {
          const state = loadState();
          delete state.puzzleHistory[pid];
          saveState(state);
          window.location.reload();
        }
        return;
      }

      const copySummaryBtn = target.closest("#copy-pack-summary-btn");
      if (copySummaryBtn) {
        const text = document.getElementById("pack-summary-emoji")?.textContent || "";
        if (text) {
          const copied = await copyText(text);
          flashButtonFeedback(copySummaryBtn, copied ? "Copied!" : "Copy failed");
        }
      }
    });
  }

  function setupHtmxLifecycle() {
    // Allow HTMX 2.x to swap server-rendered 400/403/404/429/503 error & retry banners
    document.body.addEventListener("htmx:beforeSwap", (evt) => {
      const status = evt.detail?.xhr?.status;
      if (
        status === 400 ||
        status === 403 ||
        status === 404 ||
        status === 429 ||
        status === 503
      ) {
        evt.detail.shouldSwap = true;
        evt.detail.isError = false;
      }
    });

    document.body.addEventListener("htmx:afterSwap", (evt) => {
      const target = evt.detail?.target || document;
      renderMath(target);
      hydrateLocalImportBoxes(target);

      const activeCard = target.querySelector
        ? target.querySelector("#active-puzzle-card") ||
          (target.id === "active-puzzle-card" ? target : null)
        : null;
      if (activeCard) {
        hintsUsedOnActive = 0;
        syncHintButtonState();
        recordSeenSourceId(activeCard.dataset.sourceId);
      }

      // Deduplicate any hint cards by data-hint-index and always resync #hint-btn after OOB swaps
      const seenHintIndexes = new Set();
      document.querySelectorAll("#hints-area .hint-card").forEach((el) => {
        const idx = el.dataset.hintIndex || "";
        if (idx && seenHintIndexes.has(idx)) {
          el.remove();
        } else if (idx) {
          seenHintIndexes.add(idx);
        }
      });
      const hintCards = document.querySelectorAll("#hints-area .hint-card");
      if (hintCards.length > hintsUsedOnActive) {
        document.querySelectorAll("#hints-area .alert-banner").forEach((el) => el.remove());
        hintsUsedOnActive = hintCards.length;
        if (!IS_AUTHENTICATED) {
          const card = document.getElementById("active-puzzle-card");
          if (card?.dataset.puzzleId) {
            const state = loadState();
            const entry = ensureHistoryEntry(state, card.dataset.puzzleId);
            entry.hints = Array.from(hintCards).map((el) => el.querySelector("p")?.textContent || "");
            saveState(state);
          }
        }
      }
      syncHintButtonState();

      // Record newly added coaching turn (guest localStorage only)
      const turnEntries = document.querySelectorAll("#coaching-thread .turn-entry");
      if (turnEntries.length > 0 && !IS_AUTHENTICATED) {
        const card = document.getElementById("active-puzzle-card");
        if (card?.dataset.puzzleId) {
          const state = loadState();
          const entry = ensureHistoryEntry(state, card.dataset.puzzleId);
          entry.turns = Array.from(turnEntries).map((el) => ({
            attempt: parseInt(el.dataset.turnAttempt || "1", 10),
            status: el.dataset.turnStatus || "partial",
            user: el.dataset.turnUser || "",
            coach: el.dataset.turnCoach || "",
          }));
          entry.timestamp = Date.now();
          saveState(state);
        }
      }

      // Handle resolution mounted (via Reveal or final/solved Attempt)
      const resCard = document.querySelector('#resolution-slot [data-resolution-card="1"]');
      if (resCard && resCard.dataset.processed !== "1") {
        resCard.dataset.processed = "1";
        handleResolutionMounted(resCard);
      }

      // Revert Elo penalty if guest reported a broken puzzle (authenticated refund is server-side OOB)
      const reportedEl = document.querySelector('[data-reported="1"]');
      if (reportedEl && reportedEl.dataset.reverted !== "1") {
        reportedEl.dataset.reverted = "1";
        if (!IS_AUTHENTICATED) {
          const card = document.getElementById("active-puzzle-card");
          if (card?.dataset.puzzleId) {
            const state = loadState();
            const entry = state.puzzleHistory[card.dataset.puzzleId];
            if (entry && !entry.reported) {
              entry.reported = true;
              if (entry.isRated && entry.eloDelta < 0) {
                state.rating = Math.max(DEFAULT_RATING, state.rating - entry.eloDelta);
                entry.eloDelta = 0;
              }
              saveState(state);
              syncHeaderStats();
            }
          }
        }
      }
    });
  }

  function registerPwa() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initServerPackProgress();
    resumeFirstUnsolvedPackSlotIfDefaultUrl();
    syncHeaderStats();
    renderMath(document.body);
    setupFilterControls();
    setupPackTopicPicker();
    setupDialogAndGlobalClicks();
    setupHtmxLifecycle();
    restoreSavedSharedPuzzleIfPresent();
    updatePackUi();
    hydrateLocalImportBoxes(document);
    registerPwa();
  });
})();
