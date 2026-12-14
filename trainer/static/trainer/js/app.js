(() => {
  "use strict";

  const STORAGE_KEY = "cp_trainer_state_v1";
  const PACK_PASS_KEY = "cp_trainer_pack_passphrase";

  const bodyDataset = document.body ? document.body.dataset : {};
  const DEFAULT_RATING = parseInt(bodyDataset.defaultRating || "800", 10);
  const ELO_K = parseInt(bodyDataset.eloK || "32", 10);

  let engagedCurrentPuzzle = false;
  let prefetchedPuzzle = null;
  let prefetchInFlight = false;
  let hintsUsedOnActive = 0;

  function loadState() {
    const empty = {
      rating: DEFAULT_RATING,
      streak: 0,
      lastSolvedDate: null,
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

  function todayIso() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function yesterdayIso() {
    const d = new Date();
    d.setDate(d.getDate() - 1);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  }

  function syncHeaderStats() {
    const state = loadState();
    const navRating = document.getElementById("nav-rating-val");
    const navStreak = document.getElementById("nav-streak-val");
    const dlgRating = document.getElementById("dlg-rating-val");
    const dlgStreak = document.getElementById("dlg-streak-val");
    const dlgSolved = document.getElementById("dlg-solved-val");
    if (navRating) navRating.textContent = String(state.rating);
    if (navStreak) navStreak.textContent = String(state.streak);
    if (dlgRating) dlgRating.textContent = String(state.rating);
    if (dlgStreak) dlgStreak.textContent = String(state.streak);
    if (dlgSolved) dlgSolved.textContent = String(state.totalSolved);

    const ratingInput = document.getElementById("filter-player-rating");
    if (ratingInput) ratingInput.value = String(state.rating);
    const excludeInput = document.getElementById("filter-exclude-ids");
    if (excludeInput) excludeInput.value = JSON.stringify(state.seenSourceIds || []);
  }

  function renderHistoryList() {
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

  function highlightCppBlocks(root = document) {
    root.querySelectorAll("pre.code-box code.language-cpp").forEach((block) => {
      if (block.dataset.highlighted === "yes") return;
      if (window.hljs && typeof window.hljs.highlightElement === "function") {
        window.hljs.highlightElement(block);
      }
      // Visually accent the exact `// TODO - CODE HERE` line safely
      if (block.textContent && block.textContent.includes("// TODO - CODE HERE")) {
        block.innerHTML = block.innerHTML.replace(
          /([^\n]*\/\/\s*TODO\s*-\s*CODE\s*HERE[^\n]*)/,
          '<span class="todo-highlight-line">$1</span>'
        );
      }
      block.dataset.highlighted = "yes";
    });
  }

  function updateStreakOnSolve(state) {
    const today = todayIso();
    if (state.lastSolvedDate === today) return;
    if (state.lastSolvedDate === yesterdayIso()) {
      state.streak = (state.streak || 0) + 1;
    } else {
      state.streak = 1;
    }
    state.lastSolvedDate = today;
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
    if (!sourceId) return;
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

  function triggerPostEngagementPrefetch() {
    const form = document.getElementById("play-filter-form");
    if (!form || engagedCurrentPuzzle || prefetchInFlight || prefetchedPuzzle) return;
    engagedCurrentPuzzle = true;
    prefetchInFlight = true;

    syncHeaderStats();
    const body = new URLSearchParams(new FormData(form));
    body.delete("prefetched_puzzle_id");

    const card = document.getElementById("active-puzzle-card");
    if (card && card.dataset.sourceId) {
      const currentExclude = JSON.parse(body.get("exclude_source_ids") || "[]");
      const srcId = parseInt(card.dataset.sourceId, 10);
      if (Number.isFinite(srcId) && !currentExclude.includes(srcId)) {
        currentExclude.push(srcId);
        body.set("exclude_source_ids", JSON.stringify(currentExclude));
      }
    }

    fetch("/api/puzzles/prefetch", {
      method: "POST",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-CSRFToken": getCsrfToken(),
      },
      body: body.toString(),
      credentials: "same-origin",
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (data && data.ok && data.puzzle_id) {
          prefetchedPuzzle = data;
        }
      })
      .catch(() => {})
      .finally(() => {
        prefetchInFlight = false;
      });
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

  function handleResolutionMounted(resEl) {
    const puzzleId = resEl.dataset.puzzleId;
    if (!puzzleId) return;
    const outcomeKind = resEl.dataset.outcomeKind || "revealed";
    const attemptNumber = parseInt(resEl.dataset.attemptNumber || "0", 10);
    const isRated = resEl.dataset.isRated === "1";
    const normDiff = parseInt(resEl.dataset.normDifficulty || "1200", 10);
    const completedCpp = resEl.querySelector("[data-completed-cpp]")?.textContent || "";
    const takeaway = resEl.querySelector("[data-takeaway-text]")?.textContent || "";
    const topics = Array.from(resEl.querySelectorAll(".topic-chip")).map((el) => el.textContent);

    const state = loadState();
    const entry = ensureHistoryEntry(state, puzzleId);
    entry.outcomeKind = outcomeKind;
    entry.attemptNumber = attemptNumber;
    entry.isRated = isRated;
    entry.timestamp = Date.now();
    entry.resolution = {
      completedCpp,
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
        updateStreakOnSolve(state);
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

    // Remove composer on reveal so player can't keep submitting
    const composer = document.getElementById("composer-block");
    if (composer) composer.innerHTML = "";
    const turnBadge = document.getElementById("turn-badge");
    if (turnBadge) turnBadge.textContent = "Finished";

    // Update Club Pack Runner progress if inside a pack (never downgrade an already-recorded slot)
    const packRoot = document.getElementById("pack-runner-root");
    if (packRoot) {
      const code = packRoot.dataset.packCode;
      const idx = parseInt(packRoot.dataset.packIndex || "0", 10);
      const total = parseInt(packRoot.dataset.packTotal || "1", 10);
      if (!state.packProgress[code]) state.packProgress[code] = {};
      if (!state.packProgress[code][puzzleId]) {
        state.packProgress[code][puzzleId] = {
          outcomeKind,
          attemptNumber: attemptNumber || 3,
        };
      }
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

    saveState(state);
    syncHeaderStats();
    updatePackUi();
    triggerPostEngagementPrefetch();
  }

  function updatePackUi() {
    const packRoot = document.getElementById("pack-runner-root");
    if (!packRoot) return;
    const code = packRoot.dataset.packCode;
    const title = packRoot.dataset.packTitle || "Club Pack";
    const puzzles = JSON.parse(packRoot.dataset.packPuzzles || "[]");
    const state = loadState();
    const progress = state.packProgress[code] || {};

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

        const snipWrap = document.createElement("div");
        snipWrap.className = "snippet-block";
        const snipHdr = document.createElement("div");
        snipHdr.className = "snippet-header";
        const lang = document.createElement("span");
        lang.className = "snippet-lang";
        lang.textContent = "Completed C++";
        snipHdr.appendChild(lang);
        const pre = document.createElement("pre");
        pre.className = "code-box";
        const code = document.createElement("code");
        code.className = "language-cpp";
        code.textContent = entry.resolution.completedCpp || "";
        pre.appendChild(code);
        snipWrap.appendChild(snipHdr);
        snipWrap.appendChild(pre);
        sec.appendChild(snipWrap);

        const tk = document.createElement("div");
        tk.className = "takeaway-box";
        const h3 = document.createElement("h3");
        h3.textContent = "Why This Works";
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
        highlightCppBlocks(slot);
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
    const bandSelect = document.getElementById("filter-band");
    const platformSelect = document.getElementById("filter-platform");
    const customRow = document.getElementById("custom-range-row");
    const minLabel = document.getElementById("custom-range-min-label");
    const maxLabel = document.getElementById("custom-range-max-label");

    function updateCustomLabels() {
      if (!platformSelect || !minLabel || !maxLabel) return;
      const isAtCoder = platformSelect.value === "atcoder";
      minLabel.textContent = isAtCoder ? "Min difficulty (AtCoder scale)" : "Min rating (CF scale)";
      maxLabel.textContent = isAtCoder ? "Max difficulty (AtCoder scale)" : "Max rating (CF scale)";
    }

    function updateBandVisibility() {
      if (!bandSelect || !customRow) return;
      customRow.hidden = bandSelect.value !== "custom";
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
        prefetchedPuzzle = null;
      });
    });

    if (bandSelect) bandSelect.addEventListener("change", () => {
      updateBandVisibility();
      prefetchedPuzzle = null;
    });
    if (platformSelect) platformSelect.addEventListener("change", () => {
      updateCustomLabels();
      prefetchedPuzzle = null;
    });
    for (const id of ["filter-topic", "filter-min-rating", "filter-max-rating", "filter-blind"]) {
      const el = document.getElementById(id);
      if (el) {
        el.addEventListener("change", () => {
          prefetchedPuzzle = null;
        });
      }
    }

    const playForm = document.getElementById("play-filter-form");
    if (playForm) {
      playForm.addEventListener("htmx:configRequest", (evt) => {
        const state = loadState();
        syncHeaderStats();
        const pfId = prefetchedPuzzle ? prefetchedPuzzle.puzzle_id : "";
        evt.detail.parameters.player_rating = String(state.rating);
        evt.detail.parameters.exclude_source_ids = JSON.stringify(state.seenSourceIds || []);
        evt.detail.parameters.prefetched_puzzle_id = pfId;
        const pfInput = document.getElementById("filter-prefetched-id");
        if (pfInput) pfInput.value = "";
        prefetchedPuzzle = null;
      });
    }

    updateCustomLabels();
    updateBandVisibility();
  }

  function setupDialogAndGlobalClicks() {
    const dialog = document.getElementById("history-dialog");
    const openBtn = document.getElementById("open-history-btn");
    if (openBtn && dialog) {
      openBtn.addEventListener("click", () => {
        syncHeaderStats();
        renderHistoryList();
        dialog.showModal();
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
    if (resetRatingBtn) {
      resetRatingBtn.addEventListener("click", () => {
        const state = loadState();
        state.rating = DEFAULT_RATING;
        saveState(state);
        syncHeaderStats();
      });
    }

    const clearSeenBtn = document.getElementById("clear-seen-btn");
    if (clearSeenBtn) {
      clearSeenBtn.addEventListener("click", () => {
        const state = loadState();
        state.seenSourceIds = [];
        saveState(state);
        syncHeaderStats();
      });
    }

    // Pack Builder passphrase persistence in sessionStorage
    const passInput = document.getElementById("pack-passphrase");
    if (passInput) {
      const savedPass = sessionStorage.getItem(PACK_PASS_KEY);
      if (savedPass && !passInput.value) passInput.value = savedPass;
      passInput.addEventListener("input", () => {
        sessionStorage.setItem(PACK_PASS_KEY, passInput.value);
      });
    }

    document.body.addEventListener("htmx:configRequest", (evt) => {
      const path = evt.detail?.path || "";
      if (path.startsWith("/api/packs")) {
        const pass =
          document.getElementById("pack-passphrase")?.value ||
          sessionStorage.getItem(PACK_PASS_KEY) ||
          "";
        if (pass) {
          evt.detail.headers["X-Pack-Passphrase"] = pass;
        }
      }
      if (path.includes("/attempt") || path.includes("/hint") || path.includes("/reveal")) {
        triggerPostEngagementPrefetch();
      }
    });

    document.body.addEventListener("click", async (evt) => {
      const target = evt.target;
      if (!(target instanceof Element)) return;

      const shareBtn = target.closest("[data-share-path]");
      if (shareBtn) {
        const sharePath = shareBtn.getAttribute("data-share-path") || "";
        const fullUrl = new URL(sharePath, window.location.origin).toString();
        try {
          if (navigator.share) {
            await navigator.share({ title: "CP Trainer", url: fullUrl });
          } else {
            await navigator.clipboard.writeText(fullUrl);
            const orig = shareBtn.textContent;
            shareBtn.textContent = "Copied!";
            setTimeout(() => {
              shareBtn.textContent = orig;
            }, 1600);
          }
        } catch {
          // User canceled share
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

      if (target.closest("#replay-fresh-btn")) {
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
          try {
            await navigator.clipboard.writeText(text);
            copySummaryBtn.textContent = "Copied!";
            setTimeout(() => {
              copySummaryBtn.textContent = "Copy Result for Chat";
            }, 1600);
          } catch {}
        }
      }
    });
  }

  function setupHtmxLifecycle() {
    // Allow HTMX 2.x to swap server-rendered 400/403/429 error & retry banners
    document.body.addEventListener("htmx:beforeSwap", (evt) => {
      const status = evt.detail?.xhr?.status;
      if (status === 400 || status === 403 || status === 429) {
        evt.detail.shouldSwap = true;
        evt.detail.isError = false;
      }
    });

    document.body.addEventListener("htmx:afterSwap", (evt) => {
      const target = evt.detail?.target || document;
      highlightCppBlocks(target);

      const activeCard = target.querySelector
        ? target.querySelector("#active-puzzle-card") ||
          (target.id === "active-puzzle-card" ? target : null)
        : null;
      if (activeCard) {
        engagedCurrentPuzzle = false;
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
        hintsUsedOnActive = hintCards.length;
        const card = document.getElementById("active-puzzle-card");
        if (card?.dataset.puzzleId) {
          const state = loadState();
          const entry = ensureHistoryEntry(state, card.dataset.puzzleId);
          entry.hints = Array.from(hintCards).map((el) => el.querySelector("p")?.textContent || "");
          saveState(state);
        }
      }
      syncHintButtonState();

      // Record newly added coaching turn
      const turnEntries = document.querySelectorAll("#coaching-thread .turn-entry");
      if (turnEntries.length > 0) {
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

      // Revert Elo penalty if user reported a broken puzzle
      const reportedEl = document.querySelector('[data-reported="1"]');
      if (reportedEl && reportedEl.dataset.reverted !== "1") {
        reportedEl.dataset.reverted = "1";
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
    });
  }

  function registerPwa() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    resumeFirstUnsolvedPackSlotIfDefaultUrl();
    syncHeaderStats();
    highlightCppBlocks(document);
    setupFilterControls();
    setupDialogAndGlobalClicks();
    setupHtmxLifecycle();
    restoreSavedSharedPuzzleIfPresent();
    updatePackUi();
    registerPwa();
  });
})();
