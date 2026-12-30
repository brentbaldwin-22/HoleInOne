// In a production build (e.g. Replit), the API is served from the same
// origin as the SPA, so the base URL is empty. In local dev the Vite
// server runs on a different port, so fall back to localhost:8000.
const API_BASE =
  import.meta.env.VITE_API_BASE ??
  (import.meta.env.DEV ? "http://localhost:8000" : "");

const USER_TOKEN_STORAGE = "golfreelz.userToken";
const VIEWER_KEY = "golfreelz.viewerId";

/**
 * A stable per-browser id, for the places we need to tell viewers apart
 * without making them sign in — the broadcast playlist, and the Shot of
 * the Week vote. Shared so both use the SAME id: two keys would mean a
 * viewer who has watched is a stranger when they come to vote.
 */
export function viewerId() {
  let id = localStorage.getItem(VIEWER_KEY);
  if (!id) {
    id = `v_${crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2)}`;
    localStorage.setItem(VIEWER_KEY, id);
  }
  return id;
}
const OPERATOR_TOKEN_STORAGE = "golfreelz.operatorToken";

export function getUserToken() {
  return localStorage.getItem(USER_TOKEN_STORAGE) || "";
}
export function setUserToken(token) {
  if (token) localStorage.setItem(USER_TOKEN_STORAGE, token);
  else localStorage.removeItem(USER_TOKEN_STORAGE);
}

export function getOperatorToken() {
  return localStorage.getItem(OPERATOR_TOKEN_STORAGE) || "";
}
export function setOperatorToken(token) {
  if (token) localStorage.setItem(OPERATOR_TOKEN_STORAGE, token);
  else localStorage.removeItem(OPERATOR_TOKEN_STORAGE);
}

async function operatorRequest(path) {
  const token = getOperatorToken();
  if (!token) throw new Error("operator login required");
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`);
  return res.json();
}

async function request(
  path,
  { method = "GET", body, adminPassword, auth = true, timeoutMs } = {},
) {
  // FormData bodies get sent as multipart/form-data — the browser
  // sets the Content-Type (incl. the boundary) automatically when we
  // *don't* set it ourselves. JSON-style bodies keep the explicit
  // application/json header.
  const isFormData =
    typeof FormData !== "undefined" && body instanceof FormData;
  const headers = {};
  if (!isFormData) headers["Content-Type"] = "application/json";
  if (adminPassword) headers["X-Admin-Password"] = adminPassword;
  if (auth) {
    const t = getUserToken();
    if (t) headers["Authorization"] = `Bearer ${t}`;
  }
  const controller = timeoutMs ? new AbortController() : null;
  const timer = controller
    ? setTimeout(() => controller.abort(), timeoutMs)
    : null;
  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      body: !body ? undefined : isFormData ? body : JSON.stringify(body),
      signal: controller?.signal,
    });
  } catch (e) {
    if (e.name === "AbortError") {
      throw new Error(
        `request timed out after ${Math.round(timeoutMs / 1000)}s`,
      );
    }
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text}`);
  }
  if (res.headers.get("content-type")?.includes("application/json")) {
    return res.json();
  }
  return res;
}

function revenueQuery({ start, end, courseId }) {
  const q = new URLSearchParams();
  if (start) q.set("start", start);
  if (end) q.set("end", end);
  if (courseId) q.set("course_id", String(courseId));
  const s = q.toString();
  return s ? `?${s}` : "";
}

export const api = {
  startWatchingCamera: (key, id) =>
    request(`/api/admin/cameras/${id}/watch`, {
      method: "POST",
      adminPassword: key,
    }),
  stopWatchingCamera: (key, id) =>
    request(`/api/admin/cameras/${id}/watch`, {
      method: "DELETE",
      adminPassword: key,
    }),
  cameraLiveFrameUrl: (id) => `${API_BASE}/api/admin/cameras/${id}/live-frame`,
  // The snapshot, as opposed to the live frame above. Fetching it does
  // NOT put the camera into streaming mode, which is the whole point:
  // the card can show every camera's view for free.
  cameraStillUrl: (id) => `${API_BASE}/api/admin/cameras/${id}/still`,
  listPublicCourses: () => request(`/api/public/courses`),
  stripeConfig: () => request(`/api/public/stripe-config`, { auth: false }),
  inviteInfo: (token) =>
    request(`/api/public/invite/${token}`, { auth: false }),
  claimContext: (token) => request(`/api/claims/${token}`, { auth: false }),
  submitClaim: (token, payload) =>
    request(`/api/claims/${token}`, {
      method: "POST",
      auth: false,
      body: payload,
    }),
  reviewContext: (token) => request(`/api/reviews/${token}`, { auth: false }),
  submitReview: (token, payload) =>
    request(`/api/reviews/${token}`, {
      method: "POST",
      auth: false,
      body: payload,
    }),
  inviteSelfie: async (token, file) => {
    const fd = new FormData();
    fd.append("selfie", file, file.name || "selfie.jpg");
    const res = await fetch(`${API_BASE}/api/public/invite/${token}/selfie`, {
      method: "POST",
      body: fd,
    });
    if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`);
    return res.json();
  },
  listShowcase: () => request(`/api/public/showcase`),
  publicStats: () => request(`/api/public/stats`, { auth: false }),
  // The site's colours, chosen in /admin. Read on every page load, so
  // it is deliberately unauthenticated and tiny.
  siteTheme: () => request(`/api/public/theme`, { auth: false }),
  courseSpotlight: (token) => request(`/api/public/courses/${token}/spotlight`, { auth: false }),
  contests: () => request(`/api/public/contests`, { auth: false }),
  shotOfWeek: (viewerId) =>
    request(
      `/api/public/shot-of-week${viewerId ? `?viewer_id=${encodeURIComponent(viewerId)}` : ""}`,
    ),
  voteShotOfWeek: (nomineeId, viewerId) =>
    request(
      `/api/public/shot-of-week/${nomineeId}/vote?viewer_id=${encodeURIComponent(viewerId)}`,
      { method: "POST" },
    ),
  adminListSotw: (key) =>
    request(`/api/admin/shot-of-week`, { adminPassword: key }),
  adminAddSotw: (key, clipId, caption) =>
    request(`/api/admin/shot-of-week`, {
      method: "POST",
      body: { clip_id: clipId, caption },
      adminPassword: key,
    }),
  adminRemoveSotw: (key, nomineeId) =>
    request(`/api/admin/shot-of-week/${nomineeId}`, {
      method: "DELETE",
      adminPassword: key,
    }),
  broadcastChannels: () => request(`/api/broadcast/channels`, { auth: false }),
  channelShareLink: (key, channelKey) =>
    request(
      `/api/broadcast/admin/channel-share/${encodeURIComponent(channelKey)}`,
      { adminPassword: key },
    ),
  sharedChannel: (token) =>
    request(`/api/broadcast/shared/${encodeURIComponent(token)}`, {
      auth: false,
    }),
  sharedChannelPlaylist: (token, limit = 200) =>
    request(
      `/api/broadcast/shared/${encodeURIComponent(token)}/playlist?limit=${limit}`,
      { auth: false },
    ),
  // ── A CHANNEL AS ONE VIDEO ────────────────────────────────────
  // Playing a channel clip by clip means a new `src` per swing, and
  // iOS throws up its player controls on every media load -- over
  // the picture, once per swing, for anyone watching full screen on
  // a phone. One file is one load. `reel: null` comes back when the
  // channel cannot be joined, and the caller plays the playlist.
  sharedChannelReel: (token) =>
    request(`/api/broadcast/shared/${encodeURIComponent(token)}/reel`,
            { auth: false }),
  broadcastChannelReel: (key) =>
    request(`/api/broadcast/channels/${encodeURIComponent(key)}/reel`,
            { auth: false }),
  broadcastChannelPlaylist: (key, limit = 200) =>
    request(`/api/broadcast/channels/${encodeURIComponent(key)}/playlist?limit=${limit}`, {
      auth: false,
    }),
  broadcastNext: (viewerId, courseId) => {
    const qs = new URLSearchParams({ viewer_id: viewerId });
    if (courseId) qs.set("course_id", courseId);
    return request(`/api/broadcast/next?${qs}`, { auth: false });
  },
  tagHighlight: (key, clipId, tag) =>
    request(
      `/api/broadcast/admin/clips/${clipId}/highlight${tag ? `?tag=${encodeURIComponent(tag)}` : ""}`,
      {
        method: "POST",
        adminPassword: key,
      },
    ),
  untagHighlight: (key, clipId) =>
    request(`/api/broadcast/admin/clips/${clipId}/highlight`, {
      method: "DELETE",
      adminPassword: key,
    }),
  autoTagHighlights: (key) =>
    request(`/api/broadcast/admin/auto-tag`, {
      method: "POST",
      adminPassword: key,
    }),
  publicProfile: (userId) =>
    request(`/api/public/profile/${userId}`, { auth: false }),
  setOperatorPassword: (key, courseId, password) =>
    request(`/api/admin/courses/${courseId}/operator-password`, {
      method: "POST",
      body: { password },
      adminPassword: key,
    }),
  operatorLogin: ({ course_token, password }) =>
    fetch(`${API_BASE}/api/operator/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ course_token, password }),
    }).then(async (r) => {
      if (!r.ok) throw new Error(`${r.status}: ${await r.text()}`);
      return r.json();
    }),
  operatorMe: () => operatorRequest(`/api/operator/me`),
  operatorDashboard: () => operatorRequest(`/api/operator/dashboard`),
  operatorParticipants: () => operatorRequest(`/api/operator/participants`),
  adminListShowcase: (key) =>
    request(`/api/admin/showcase`, { adminPassword: key }),
  updateShowcase: (key, position, payload) =>
    request(`/api/admin/showcase/${position}`, {
      method: "PATCH",
      body: payload,
      adminPassword: key,
    }),
  clearShowcase: (key, position) =>
    request(`/api/admin/showcase/${position}`, {
      method: "DELETE",
      adminPassword: key,
    }),
  uploadShowcase: (key, position, formData, onProgress) =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/admin/showcase/${position}/upload`);
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onProgress)
          onProgress(Math.round((e.loaded / e.total) * 100));
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.send(formData);
    }),
  courseByToken: (token) => request(`/api/public/courses/${token}`),
  teeTimes: (token, date) =>
    request(
      `/api/public/courses/${token}/tee-times${date ? `?date=${date}` : ""}`,
    ),
  register: async (formData) => {
    const headers = {};
    const t = getUserToken();
    if (t) headers["Authorization"] = `Bearer ${t}`;
    const res = await fetch(`${API_BASE}/api/public/register`, {
      method: "POST",
      headers,
      body: formData,
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(`${res.status}: ${text}`);
    }
    return res.json();
  },

  // ---- User auth ----
  signup: (payload) =>
    request(`/api/auth/signup`, { method: "POST", body: payload, auth: false }),
  login: (payload) =>
    request(`/api/auth/login`, { method: "POST", body: payload, auth: false }),
  me: () => request(`/api/auth/me`),
  myRounds: () => request(`/api/auth/me/rounds`),
  forgotPassword: (email) =>
    request(`/api/auth/forgot`, { method: "POST", body: { email }, auth: false }),
  resetPassword: (token, password) =>
    request(`/api/auth/reset`, { method: "POST", body: { token, password }, auth: false }),
  updateMe: (body) => request(`/api/auth/me`, { method: "PATCH", body }),
  changePassword: (body) => request(`/api/auth/me/password`, { method: "POST", body }),
  mySwings: () => request(`/api/auth/me/swings`),
  analyseMySwing: (clipId, force = false) =>
    request(`/api/auth/me/swings/${clipId}/analysis${force ? "?force=1" : ""}`, { method: "POST", timeoutMs: 240000 }),
  // TEMPORARY: one swing through several models, admin only.
  compareSwingModels: (clipId, adminPassword) =>
    request(`/api/auth/me/swings/${clipId}/compare-models`, {
      method: "POST", adminPassword, timeoutMs: 400000,
    }),
  myBuddies: () => request(`/api/auth/me/buddies`),
  myRoundClips: (participantId) =>
    request(`/api/auth/me/rounds/${participantId}/clips`),
  selfieUrl: (path) => `${API_BASE}/uploads/${path}`,
  // A server-side path (one that already starts with a slash) made
  // fetchable from wherever the SPA is running. Empty base in a
  // production build, where the API is the same origin.
  mediaUrl: (path) => (path ? `${API_BASE}${path}` : null),

  gallery: (token) => request(`/api/gallery/${token}`),
  // Picking your own shots. The candidate list is one group, cut on the
  // gaps between groups rather than a window around the tee time -- see
  // backend/app/services/clip_picker.py.
  galleryCandidates: (token, offset = 0) =>
    request(`/api/gallery/${token}/candidates?offset=${offset}`, { auth: false }),
  claimClips: (token, clipIds) =>
    request(`/api/gallery/${token}/claim`, {
      method: "POST", auth: false, body: { clip_ids: clipIds },
    }),
  unclaimClip: (token, clipId) =>
    request(`/api/gallery/${token}/unclaim`, {
      method: "POST", auth: false, body: { clip_id: clipId },
    }),
  flagClip: (token, clipId, note) =>
    request(`/api/gallery/${token}/clips/${clipId}/flag`, {
      method: "POST",
      body: { note },
    }),

  listCourses: (key) => request(`/api/admin/courses`, { adminPassword: key }),
  createCourse: (key, payload) =>
    request(`/api/admin/courses`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  updateCourse: (key, id, payload) =>
    request(`/api/admin/courses/${id}`, {
      method: "PATCH",
      body: payload,
      adminPassword: key,
    }),
  stats: (key) => request(`/api/admin/stats`, { adminPassword: key }),
  // Disk headroom. Reachable only with the admin header, so there was
  // no way to see it from a browser at all -- and a full disk is what
  // stops previews rendering, frames extracting and video streaming,
  // none of which say "disk" when they fail.
  storage: (key) => request(`/api/admin/storage`, { adminPassword: key }),
  // THE THREE SWEEPS, ALL DRY BY DEFAULT. Nothing any of them deletes
  // can be recovered, so the caller asks for a dry run first, reads
  // the sample, and only then passes dryRun: false. The server
  // defaults to a dry run too, so a missing flag cannot delete.
  sweepImages: (key, { dryRun = true, hours } = {}) =>
    request(
      `/api/admin/storage/images?dry_run=${dryRun ? "true" : "false"}`
      + (hours != null ? `&hours=${hours}` : ""),
      { method: "POST", adminPassword: key },
    ),
  sweepHeadroom: (key, { dryRun = true, minFreeGb } = {}) =>
    request(
      `/api/admin/storage/headroom?dry_run=${dryRun ? "true" : "false"}`
      + (minFreeGb != null ? `&min_free_gb=${minFreeGb}` : ""),
      { method: "POST", adminPassword: key },
    ),
  sweepRetention: (key, { dryRun = true, days } = {}) =>
    request(
      `/api/admin/storage/retention?dry_run=${dryRun ? "true" : "false"}`
      + (days != null ? `&days=${days}` : ""),
      { method: "POST", adminPassword: key },
    ),
  // --- Player identification ---
  // `start`/`end` are ISO instants the CALLER built from its own local
  // midnight. The server cannot derive the day: its datetimes are naive
  // UTC and a course carries no timezone.
  identifyCourses: (key, { start, end }) =>
    request(
      `/api/admin/identify/courses?start=${encodeURIComponent(start)}`
      + `&end=${encodeURIComponent(end)}`,
      { adminPassword: key },
    ),
  // Everyone who signed up. Course and window are both optional filters.
  identifyRoster: (key, { courseId, start, end } = {}) => {
    const q = new URLSearchParams();
    if (courseId) q.set("course_id", courseId);
    if (start) q.set("start", start);
    if (end) q.set("end", end);
    return request(`/api/admin/identify/roster?${q}`, { adminPassword: key });
  },
  identifyDay: (key, { courseId, start, end }) =>
    request(
      `/api/admin/identify/day?course_id=${courseId}`
      + `&start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`,
      { adminPassword: key },
    ),
  identifyPending: (key, { start, end }) =>
    request(
      `/api/admin/identify/pending?start=${encodeURIComponent(start)}`
      + `&end=${encodeURIComponent(end)}`,
      { adminPassword: key },
    ),
  // Slow on first call for a clip (it scans the video for the tracer),
  // instant afterwards -- the frame is cached beside the clip.
  identifyStill: (key, clipId) =>
    request(`/api/admin/identify/clips/${clipId}/still`, {
      method: "POST", adminPassword: key,
    }),
  adminSignIn: (key, username) =>
    request(`/api/admin/signin`, {
      method: "POST", adminPassword: key, body: { username },
    }),
  identifyPair: (key, clipId, participantId) =>
    request(
      `/api/admin/identify/clips/${clipId}/pair?participant_id=${participantId}`,
      { method: "POST", adminPassword: key },
    ),
  identifyUnpair: (key, clipId) =>
    request(`/api/admin/identify/clips/${clipId}/unpair`, {
      method: "POST", adminPassword: key,
    }),
  revenueReport: (key, { start, end, courseId } = {}) =>
    request(`/api/admin/revenue${revenueQuery({ start, end, courseId })}`, {
      adminPassword: key,
    }),
  // The .xlsx comes back as bytes, and the admin password travels in a
  // header — so this cannot be a plain <a href>, which is why it hands
  // back a Blob for the caller to save rather than a URL.
  revenueWorkbook: async (key, { start, end, courseId } = {}) => {
    const res = await request(
      `/api/admin/revenue.xlsx${revenueQuery({ start, end, courseId })}`,
      { adminPassword: key },
    );
    const disposition = res.headers.get("content-disposition") || "";
    const match = /filename="?([^"]+)"?/.exec(disposition);
    return {
      blob: await res.blob(),
      filename: match ? match[1] : "teevision-revenue.xlsx",
    };
  },
  flaggedClips: (key) =>
    request(`/api/admin/flagged-clips`, { adminPassword: key }),
  listAllClips: (key, limit = 100, offset = 0) =>
    request(
      `/api/admin/clips?limit=${limit}&offset=${offset}`,
      { adminPassword: key },
    ),
  listBroadcastClips: (key, limit = 100, offset = 0) =>
    request(
      `/api/admin/broadcast-clips?limit=${limit}&offset=${offset}`,
      { adminPassword: key },
    ),
  makeClipVertical: (key, clipId, force = false) =>
    request(`/api/admin/clips/${clipId}/vertical${force ? "?force=1" : ""}`, {
      method: "POST",
      adminPassword: key,
      // One render is pose detection, a tracer scan and an ffmpeg
      // pass, on a shared CPU. At 180s a slow one aborted and the
      // page said "Load failed" — which reads as a broken render
      // rather than an impatient client, and hides the readout that
      // would have explained it.
      timeoutMs: 300000,
    }),
  // Generated on first call and cached on the row, so this is slow
  // once per clip and instant after. The timeout is generous because
  // the first call is a motion scan plus a vision call on a shared
  // CPU; a cached one returns immediately.
  clipSwingReview: (key, clipId, force = false) =>
    request(`/api/admin/clips/${clipId}/swing-review${force ? "?force=1" : ""}`, {
      method: "POST",
      adminPassword: key,
      timeoutMs: 180000,
    }),
  setClipBroadcast: (key, clipId, broadcast) =>
    request(`/api/admin/clips/${clipId}/broadcast`, {
      method: "POST",
      body: broadcast == null ? {} : { broadcast: !!broadcast },
      adminPassword: key,
    }),
  deleteClip: (key, clipId) =>
    request(`/api/admin/clips/${clipId}`, {
      method: "DELETE",
      adminPassword: key,
    }),
  listLongUploads: (key, limit = 100, offset = 0, opts = {}) => {
    const params = new URLSearchParams({ limit, offset });
    if (opts.course) params.set("course", opts.course);
    if (opts.sort) params.set("sort", opts.sort);
    if (opts.order) params.set("order", opts.order);
    // "" means every trigger, so only send a real one.
    if (opts.trigger) params.set("trigger", opts.trigger);
    // ZONE 0 IS A ZONE. `if (opts.zone)` drops index 0 — the box
    // labelled "Zone 1" on screen — and silently widens the filter to
    // everything, which is then what Select-all-loaded selects. The
    // stored index is zero-based; the UI converts for display.
    if (opts.zone != null && opts.zone !== "") {
      params.set("zone", String(opts.zone));
    }
    // One upload, by id — the same row shape, for a screen that wants
    // exactly one recording rather than a page of them.
    if (opts.uploadId) params.set("upload_id", String(opts.uploadId));
    return request(
      `/api/admin/long-uploads?${params.toString()}`,
      { adminPassword: key },
    );
  },

  // ---- production flow ----
  flowRaw: (key, { courseId = 0, limit = 40, offset = 0, day = "",
                   zone = null } = {}) => {
    const p = new URLSearchParams({ course_id: String(courseId),
                                    limit: String(limit),
                                    offset: String(offset) });
    // THE DAY IS THE COURSE'S OWN, not UTC: an evening round is one
    // day to everybody who was standing there and two in UTC.
    api.flowFilterParams(p, { day, zone });
    return request(`/api/admin/flow/raw?${p}`, { adminPassword: key });
  },

  flowStart: (key, uploadId) =>
    request(`/api/admin/flow/raw/${uploadId}/start`,
            { method: "POST", adminPassword: key }),

  flowRawOne: (key, uploadId) =>
    // ONE RECORDING, not a page of forty filtered on the client. The
    // manual cutter is opened by id and the recording it wants is
    // very often not on the first page of the list.
    request(`/api/admin/flow/raw/${uploadId}`, { adminPassword: key }),

  flowReset: (key, { day = "", zone = null } = {}) => {
    // START OVER: delete this flow's cuts and drafts and go back to
    // the raw clips. Takes the page's own filter, so "start over"
    // while looking at one day means that day.
    const p = new URLSearchParams();
    api.flowFilterParams(p, { day, zone });
    return request(`/api/admin/flow/reset?${p}`,
                   { method: "POST", adminPassword: key });
  },

  flowDeleteCut: (key, cutId) =>
    // The undo for the hand cutter. Removes the cut and both angle
    // files; any draft produced from it survives, unpointed.
    request(`/api/admin/flow/cuts/${cutId}`,
            { method: "DELETE", adminPassword: key }),

  flowManualCut: (key, uploadId, impactSec) =>
    // THE STRIKE, AND THE CUTTER'S OWN WINDOW AROUND IT. No
    // microphone and no gates -- the operator watched the recording
    // and said where the ball is hit, and the server takes four
    // seconds before it and eight after, exactly as it does around a
    // peak the microphone heard. Frame-accurate, so it takes a few
    // seconds; the page is built not to wait on it.
    request(`/api/admin/flow/raw/${uploadId}/manual-cut`, {
      method: "POST",
      body: { impact_sec: impactSec },
      adminPassword: key,
      // BOUNDED, because without a timeout a cut that never comes
      // back leaves its mark shimmering "cutting…" for the rest of
      // the session -- indistinguishable from one still working, and
      // the operator has no way to retry it. Two minutes is far past
      // a two-stage-seek cut of thirteen seconds; anything that slow
      // has gone wrong and should say so.
      timeoutMs: 120_000,
    }),

  flowStartCuts: (key, uploadId) =>
    // THE SAME RUN, STOPPED AFTER THE CUTS. The produce is the
    // expensive half and the half most often done by hand, so this
    // fills the cuts column and leaves each cut waiting for Produce
    // Clip. Filed under the same status key, because it is the same
    // recording.
    request(`/api/admin/flow/raw/${uploadId}/cut`,
            { method: "POST", adminPassword: key }),

  flowStatus: (key, uploadId) =>
    request(`/api/admin/flow/raw/${uploadId}/status`, { adminPassword: key }),

  flowActive: (key) =>
    // EVERY RECORDING BEING WORKED ON, by anybody — this page, another
    // tab, another operator, another backend. `flowStatus` answers for
    // one recording and the page only asked about its own work, so
    // somebody else's produce was invisible here. One call because the
    // answer is tiny: produce serialises site-wide.
    request(`/api/admin/flow/active`, { adminPassword: key }),

  flowDeleteRaw: (key, uploadId) =>
    // THE WHOLE RECORDING: its cuts and their files, its drafts, the
    // source videos and the camera event behind them. Refused when
    // any clip from it has been broadcast.
    request(`/api/admin/flow/raw/${uploadId}`,
            { method: "DELETE", adminPassword: key }),

  flowProduceReport: (key, uploadId) =>
    // WHAT THE LAST PRODUCE WAS TRYING TO DO, off the row rather than
    // out of a running process's memory -- so it survives the run
    // that made it, and a backend restart.
    request(`/api/admin/flow/raw/${uploadId}/produce-report`,
            { adminPassword: key }),

  flowClaimClips: (key, uploadId) =>
    // ADOPT WHAT THIS PAGE PRODUCED. Editing a draft or adding a
    // swing goes through the wizard's produce, which writes a NEW
    // clip row with no flow stamp on it -- so the corrected draft
    // disappeared from the column it was corrected in. Called once
    // the produce has finished, never on every poll: a clip produced
    // from the Production page is not this flow's.
    request(`/api/admin/flow/raw/${uploadId}/claim`,
            { method: "POST", adminPassword: key }),

  flowDeleteClip: (key, clipId) =>
    request(`/api/admin/flow/clips/${clipId}`,
            { method: "DELETE", adminPassword: key }),

  // THE PAGE'S FILTER, written once. Four requests make the flow
  // page and a filter sent on only one of them is how it ends up
  // saying "No recordings" over three columns of another day's work.
  // Zone 0 is a zone, so the test is `!= null`, not truthiness.
  flowFilterParams: (p, { day = "", zone = null } = {}) => {
    if (day) p.set("day", day);
    if (zone != null && zone !== "") p.set("zone", String(zone));
    return p;
  },
  flowCounts: (key, { day = "", zone = null } = {}) => {
    const p = api.flowFilterParams(new URLSearchParams(), { day, zone });
    const q = p.toString();
    return request(`/api/admin/flow/counts${q ? `?${q}` : ""}`,
                   { adminPassword: key });
  },
  flowClips: (key, { stage = "draft", broadcast = "", courseId = 0,
                     limit = 60, offset = 0, uploadId = 0,
                     flowOnly = null, day = "", zone = null } = {}) => {
    const p = new URLSearchParams({ stage, limit, offset });
    if (broadcast !== "") p.set("broadcast", broadcast);
    if (courseId) p.set("course_id", courseId);
    if (uploadId) p.set("upload_id", uploadId);
    if (flowOnly !== null) p.set("flow_only", flowOnly ? "1" : "0");
    api.flowFilterParams(p, { day, zone });
    return request(`/api/admin/flow/clips?${p}`, { adminPassword: key });
  },
  // ── BOTH PIPELINES, ON ONE SWING, SEQUENTIALLY ─────────────────
  // Produces the swing twice -- the four-encode path and the single
  // pass -- into throwaway files, and reports how the two outputs
  // differ. Writes nothing: no clip row, no participant, nothing in
  // Draft Produced. Minutes, because it is two whole productions on
  // one core, so the timeout is generous.
  comparePipelines: (key, uploadId, slot) =>
    request(`/api/admin/long-uploads/${uploadId}/compare-pipelines`, {
      method: "POST",
      body: { slot },
      adminPassword: key,
      timeoutMs: 10 * 60_000,
    }),
  // The same swing through the same pipeline with three different
  // tracers. Longer than comparePipelines: three productions rather
  // than two, and the first pays for the shared clean composite.
  compareTracerStyles: (key, uploadId, slot, styles) =>
    request(`/api/admin/long-uploads/${uploadId}/compare-tracer-styles`, {
      method: "POST",
      body: { slot, ...(styles ? { styles } : {}) },
      adminPassword: key,
      timeoutMs: 15 * 60_000,
    }),
  flowCuts: (key, { uploadId = 0, produced = "", limit = 80,
                    offset = 0, day = "", zone = null } = {}) => {
    const p = new URLSearchParams({ limit, offset });
    if (uploadId) p.set("upload_id", uploadId);
    if (produced !== "") p.set("produced", produced);
    api.flowFilterParams(p, { day, zone });
    return request(`/api/admin/flow/cuts?${p}`, { adminPassword: key });
  },
  flowAccept: (key, clipId, by) => {
    const fd = new FormData();
    if (by) fd.append("by", by);
    return request(`/api/admin/flow/clips/${clipId}/accept`,
                   { method: "POST", body: fd, adminPassword: key });
  },
  flowUnaccept: (key, clipId) =>
    request(`/api/admin/flow/clips/${clipId}/unaccept`,
            { method: "POST", adminPassword: key }),
  flowBroadcast: (key, clipId, on) => {
    const fd = new FormData();
    fd.append("on", on ? "true" : "false");
    return request(`/api/admin/flow/clips/${clipId}/broadcast`,
                   { method: "POST", body: fd, adminPassword: key });
  },

  // ---- audio1 labels ----
  //
  // THE POINT OF audio1. Everything it measures is a guess about
  // which numbers separate a strike from a voice; only a person
  // saying which was which settles it, and these three calls are how
  // that gets written down.
  // THE STARTING GATES FOR EACH TEE BOX, and what each gate asks.
  // Served rather than written into the page: one definition of what
  // a gate reads, so a preset changed on the server cannot leave a
  // stale copy in front of an operator.
  audioGatePresets: (key) =>
    request("/api/admin/audio-gate-presets", { adminPassword: key }),

  applyAudioGatePreset: (key, uploadId, { preset, zone, arm, gates }) => {
    const fd = new FormData();
    // EITHER THE VALUES ON THE SCREEN OR A PRESET. `gates` wins when
    // given: a preset is where a tee box starts, and what gets armed
    // is almost never exactly that. A gate the operator switched OFF
    // is sent as null rather than left out, because omitting it would
    // leave whatever was stored before in force.
    if (gates) fd.append("gates_json", JSON.stringify(gates));
    fd.append("preset", preset || "");
    // "" is the hole's own setting, which is what a camera with no
    // zones drawn has — so an empty zone is sent, not omitted.
    fd.append("zone", zone == null ? "" : String(zone));
    fd.append("arm", arm ? "true" : "false");
    return request(`/api/admin/long-uploads/${uploadId}/audio-gate-preset`,
                   { method: "POST", body: fd, adminPassword: key });
  },

  listAudioLabels: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/audio-labels`,
            { adminPassword: key }),

  saveAudioLabel: (key, uploadId, { peakTimeSec, label, kind, note,
                                    measurements }) => {
    const fd = new FormData();
    fd.append("peak_time_sec", String(peakTimeSec));
    fd.append("label", label);
    if (kind) fd.append("kind", kind);
    if (note) fd.append("note", note);
    // FROZEN WITH THE LABEL. The run that produced these is a test
    // cut — not stored, and re-run with different knobs ten minutes
    // later — so the numbers travel with the verdict rather than
    // being looked up against a run that has since moved.
    if (measurements) {
      fd.append("measurements_json", JSON.stringify(measurements));
    }
    return request(`/api/admin/long-uploads/${uploadId}/audio-labels`,
                   { method: "POST", body: fd, adminPassword: key });
  },

  deleteAudioLabel: (key, uploadId, labelId) =>
    request(`/api/admin/long-uploads/${uploadId}/audio-labels/${labelId}`,
            { method: "DELETE", adminPassword: key }),

  // MEASURE WHERE A PERSON POINTS, for a strike the detector never
  // found. Comes back with source "manual" and how far it snapped.
  audioMeasureAt: (key, uploadId, atSec, snapMs) => {
    const fd = new FormData();
    fd.append("at_sec", String(atSec));
    if (snapMs != null) fd.append("snap_ms", String(snapMs));
    return request(
      `/api/admin/long-uploads/${uploadId}/audio-measure-at`,
      { method: "POST", body: fd, adminPassword: key });
  },

  // A plain link, so the browser downloads it. `upload_id=0` is every
  // upload, which is the normal case: one clip is never a training
  // set.
  audioLabelsCsvUrl: (uploadId = 0) =>
    `${API_BASE}/api/admin/audio-labels.csv?upload_id=${uploadId}`,

  // ---- Swing audit ----
  // A LONG TIMEOUT ON PURPOSE. The first call decodes every clip to
  // build its frame strip and measure its heat; after that the
  // renders are cached and it returns immediately. `refresh` rebuilds
  // them, which is what you want after changing a threshold.
  swingAudit: (key, limit = 30, refresh = false) =>
    request(
      `/api/admin/swing-audit?limit=${limit}${refresh ? "&refresh=1" : ""}`,
      // Measured: ~1.5s a clip to decode, measure and build a strip,
      // and Render's shared CPU runs 2-3x slower than that. Thirty
      // clips is comfortably inside this; the cache makes every later
      // load instant.
      { adminPassword: key, timeoutMs: 900000 },
    ),

  // ---- Camera-event production queue ----
  listCameraEvents: (key, limit = 100, offset = 0) =>
    request(
      `/api/admin/camera-events?limit=${limit}&offset=${offset}`,
      { adminPassword: key },
    ),
  sweepMissingPreviews: (key, opts = {}) =>
    request(`/api/admin/previews/sweep`, {
      method: "POST",
      adminPassword: key,
      body: opts,
    }),
  produceQueue: (key) =>
    request(`/api/admin/produce-queue`, { adminPassword: key }),
  setProduceQueuePaused: (key, paused) =>
    request(`/api/admin/produce-queue/pause`, {
      method: "POST",
      adminPassword: key,
      body: { paused },
    }),
  reprocessCameraEvent: (key, eventId) =>
    request(`/api/admin/camera-events/${eventId}/reprocess`, {
      method: "POST",
      adminPassword: key,
    }),
  deleteCameraEvent: (key, eventId) =>
    request(`/api/admin/camera-events/${eventId}`, {
      method: "DELETE",
      adminPassword: key,
    }),

  // ---- Cameras (always-on capture devices) ----
  // On-demand capture. Fires the same path a real trigger does, so the
  // clip lands on Production like any other. Tee cameras only — the
  // paired green records because its tee tells it to.
  captureCamera: (key, cameraId, seconds = 30) =>
    request(`/api/admin/cameras/${cameraId}/capture?seconds=${seconds}`, {
      method: "POST",
      adminPassword: key,
    }),
  focusMode: (key, cameraId, seconds = 600) =>
    request(`/api/admin/cameras/${cameraId}/focus-mode`, {
      method: "POST",
      adminPassword: key,
      body: { seconds },
    }),
  // Zoom / focus on an IP camera's motorised lens. Queued server-side
  // and applied by the recorder on its next poll — the backend cannot
  // reach the camera itself.
  cameraLens: (key, cameraId, op, amount = 0) => {
    // THE ADMIN API IS FORM-ENCODED, NOT JSON. The endpoint declares
    // Form(...), which FastAPI answers with a 422 when handed an
    // application/json body -- so a plain object here fails before the
    // command queue is ever touched, and the camera never hears a
    // thing. That is exactly how this shipped broken the first time.
    const fd = new FormData();
    fd.append("op", op);
    fd.append("amount", String(amount ?? 0));
    return request(`/api/admin/cameras/${cameraId}/lens`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  // Drive the zoom to a position along its travel, 0 wide, 1 tele. The
  // lens has no absolute mode: the backend works out the move from the
  // position it has been COUNTING and plans it into legal steps. Needs
  // both ends marked first, or it 409s.
  cameraZoom: (key, cameraId, fraction) => {
    const fd = new FormData();   // Form(...) endpoint — see cameraLens
    fd.append("fraction", String(fraction));
    return request(`/api/admin/cameras/${cameraId}/zoom`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  // "The lens is against its wide (or tele) stop right now." The only
  // unambiguous position on a lens that cannot report one, so it is
  // both the calibration and the repair when the count has drifted.
  cameraZoomEnd: (key, cameraId, end) => {
    const fd = new FormData();   // Form(...) endpoint — see cameraLens
    fd.append("end", end);
    return request(`/api/admin/cameras/${cameraId}/zoom-end`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  // Shutter on an IP camera. Same queue as the lens, same reason: the
  // backend cannot reach the camera. `preset: "read"` changes nothing
  // and just asks the camera what it has.
  cameraExposure: (key, cameraId, preset, wdr = null) => {
    const fd = new FormData();   // Form(...) endpoint — see cameraLens
    fd.append("preset", preset);
    if (wdr !== null) fd.append("wdr", wdr ? "1" : "0");
    return request(`/api/admin/cameras/${cameraId}/exposure`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  // Ask the camera what its video stream is set to. The answer lands on
  // the agent's next heartbeat, so reload the list a few seconds later.
  readStreamProfile: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/stream-profile`, {
      method: "POST",
      adminPassword: key,
    }),
  // The boxes a person must stand in for a tee camera to trigger. One
  // per tee; the agent picks them up on its next status poll.
  setTeeZones: (key, cameraId, boxes, frameW, frameH) => {
    const fd = new FormData();   // Form(...) endpoint — see cameraLens
    fd.append("boxes", JSON.stringify(boxes));
    fd.append("frame_w", String(frameW));
    fd.append("frame_h", String(frameH));
    return request(`/api/admin/cameras/${cameraId}/tee-zones`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  // The putting surface, as a polygon on the green camera's own picture.
  setGreenOutline: (key, cameraId, points, frameW, frameH) => {
    const fd = new FormData();   // Form(...) endpoint — see setTeeZones
    fd.append("points", JSON.stringify(points));
    fd.append("frame_w", String(frameW));
    fd.append("frame_h", String(frameH));
    return request(`/api/admin/cameras/${cameraId}/green-outline`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  // The same finder, aimed at ONE capture's green clip rather than at
  // whatever the camera recorded last — which is a lottery.
  // `opts.cut_id` scopes the plates to one cut's own seconds. See the
  // endpoint: a recording of four tee shots has four balls on it by
  // the last frame, and the whole-clip pair cannot say which swing
  // put each one there.
  greenRestForUpload: (key, uploadId, opts = {}) =>
    request(`/api/admin/long-uploads/${uploadId}/green-rest`, {
      method: "POST",
      adminPassword: key,
      body: opts,
      // Long enough for a cold clip on a busy box: the first run after
      // a redeploy downloads the raw before it can look at it. Without
      // a timeout of our own the browser's gives up first and reports
      // "Failed to fetch", which says nothing about what was slow.
      timeoutMs: 240_000,
    }),
  greenRestTest: (key, cameraId, opts = {}) =>
    request(`/api/admin/cameras/${cameraId}/green-rest-test`, {
      method: "POST",
      adminPassword: key,
      body: opts,          // {before_sec, after_sec} — blank = each end
    }),
  stopFocusMode: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/focus-mode/stop`, {
      method: "POST",
      adminPassword: key,
    }),
  // ---- Green-camera calibration (image px -> feet on the green) ----
  getGreenCalibration: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/calibration`, { adminPassword: key }),
  // WHERE THE NOISE STOPS on this camera, and a frame to draw it on.
  // The ascent sweep searches only above this line; below it is the
  // treeline, the houses and the flag, all of them competing for its
  // ten-blobs-a-frame budget against a ball at 180 yards.
  getCameraSkyLine: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/sky-line`, { adminPassword: key }),
  setCameraSkyLine: (key, cameraId, body) =>
    // {sky_line_frac, search_left_frac, search_right_frac} — only the
    // keys present are written, so saving one edge cannot silently
    // clear the others. null for a key clears that one.
    request(`/api/admin/cameras/${cameraId}/sky-line`, {
      method: "POST",
      body,
      adminPassword: key,
    }),
  cameraCalibrationSource: (key, cameraId) =>
    // A dual-camera capture from this camera's pair, to fit the
    // green->tee homography on. The frames are only backdrops to click
    // ground features in, so any capture from the pair will do and the
    // most recent one is used.
    request(`/api/admin/cameras/${cameraId}/calibration-source`, {
      adminPassword: key,
    }),
  calibrateGreenCamera: (key, cameraId, { imagePoints, worldPoints, pin, book }) =>
    request(`/api/admin/cameras/${cameraId}/calibrate`, {
      method: "POST",
      adminPassword: key,
      body: {
        image_points: imagePoints, world_points: worldPoints,
        pin: pin || null,
        // The corners and the measured grid scale that produced this
        // fit, so it can be adjusted later instead of re-done.
        book: book || null,
      },
    }),
  // What this camera is calibrated to, and the yardage-book page it
  // was set up from. Both persist on the camera until changed, which
  // is why the calibrator can open on the overlay rather than on a
  // file picker.
  getGreenCalibration: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/calibration`, {
      adminPassword: key,
    }),
  uploadGreenBook: (key, cameraId, file) => {
    const fd = new FormData();
    fd.append("image", file);
    return request(`/api/admin/cameras/${cameraId}/green-book`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  clearGreenBook: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/green-book`, {
      method: "DELETE",
      adminPassword: key,
    }),
  measureGreenPoint: (key, cameraId, x, y) =>
    request(`/api/admin/cameras/${cameraId}/measure`, {
      method: "POST",
      adminPassword: key,
      body: { x, y },
    }),
  listCameras: (key) => request(`/api/admin/cameras`, { adminPassword: key }),
  createCamera: (key, {
    courseId, assignedHole, assignedRole, name,
    kind, streamHost, streamPort, streamPath, streamSubstreamPath,
    streamUsername, streamModel,
  }) => {
    const fd = new FormData();
    fd.append("course_id", String(courseId));
    fd.append("assigned_hole", String(assignedHole));
    fd.append("assigned_role", assignedRole);
    fd.append("name", name || "");
    fd.append("kind", kind || "pi");
    // Only meaningful for an IP camera; harmless empties otherwise.
    fd.append("stream_host", streamHost || "");
    fd.append("stream_port", String(streamPort || 554));
    fd.append("stream_path", streamPath || "");
    fd.append("stream_substream_path", streamSubstreamPath || "");
    fd.append("stream_username", streamUsername || "");
    fd.append("stream_model", streamModel || "");
    return request(`/api/admin/cameras`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  pairCameras: (key, cameraId, partnerId) => {
    const fd = new FormData();
    fd.append("partner_id", String(partnerId));
    return request(`/api/admin/cameras/${cameraId}/pair`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  unpairCamera: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/unpair`, {
      method: "POST",
      adminPassword: key,
    }),
  rotateCameraToken: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}/rotate-token`, {
      method: "POST",
      adminPassword: key,
    }),
  updateCamera: (key, cameraId, patch) => {
    const fd = new FormData();
    if (patch.name !== undefined) fd.append("name", patch.name || "");
    if (patch.enabled !== undefined)
      fd.append("enabled", patch.enabled ? "true" : "false");
    if (patch.triggeringEnabled !== undefined)
      fd.append("triggering_enabled", patch.triggeringEnabled ? "true" : "false");
    // WHICH mechanism may fire, where the line above is whether any
    // may. Sent independently so turning the dwell off cannot disturb
    // the audio setting on the same camera.
    if (patch.audioTriggerEnabled !== undefined)
      fd.append(
        "audio_trigger_enabled",
        patch.audioTriggerEnabled ? "true" : "false");
    if (patch.dwellTriggerEnabled !== undefined)
      fd.append(
        "dwell_trigger_enabled",
        patch.dwellTriggerEnabled ? "true" : "false");
    if (patch.note !== undefined) fd.append("note", patch.note || "");
    // NO teeBoxRoi HERE. The camera patch endpoint still accepts one
    // for manual use, but it takes a bare {x,y,w,h} — which would
    // overwrite the trigger zones and the frame size they were drawn
    // against with a single box. Zones have their own endpoint, which
    // validates them; this door had no callers and only led somewhere
    // bad.
    if (patch.courseId !== undefined)
      fd.append("course_id", String(patch.courseId));
    if (patch.assignedHole !== undefined)
      fd.append("assigned_hole", String(patch.assignedHole));
    if (patch.assignedRole !== undefined)
      fd.append("assigned_role", patch.assignedRole);
    if (patch.ballSide !== undefined)
      fd.append("ball_side", patch.ballSide || "auto");
    if (patch.kind !== undefined) fd.append("kind", patch.kind || "pi");
    if (patch.streamHost !== undefined)
      fd.append("stream_host", patch.streamHost || "");
    if (patch.streamPort !== undefined)
      fd.append("stream_port", String(patch.streamPort || 554));
    if (patch.streamPath !== undefined)
      fd.append("stream_path", patch.streamPath || "");
    if (patch.streamSubstreamPath !== undefined)
      fd.append("stream_substream_path", patch.streamSubstreamPath || "");
    if (patch.streamUsername !== undefined)
      fd.append("stream_username", patch.streamUsername || "");
    if (patch.streamModel !== undefined)
      fd.append("stream_model", patch.streamModel || "");
    return request(`/api/admin/cameras/${cameraId}/update`, {
      method: "POST",
      adminPassword: key,
      body: fd,
    });
  },
  deleteCamera: (key, cameraId) =>
    request(`/api/admin/cameras/${cameraId}`, {
      method: "DELETE",
      adminPassword: key,
    }),
  reprocessLongUpload: (key, uploadId, formData) =>
    // Re-runs the segmenter + AI tracer + composite on a stored long
    // upload. XHR-based so we get FormData support without rewriting
    // the request helper.
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open(
        "POST",
        `${API_BASE}/api/admin/long-uploads/${uploadId}/reprocess`,
      );
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.send(formData);
    }),
  deleteLongUpload: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}`, {
      method: "DELETE",
      adminPassword: key,
    }),
  autoDetectLongUpload: (key, uploadId) =>
    // Cheap detection (audio impact + one Claude handedness call).
    // Typically returns in 5-10s; bump the helper's default timeout
    // so the Edit-wizard spinner doesn't fall over on cold-start.
    request(`/api/admin/long-uploads/${uploadId}/auto-detect`, {
      method: "POST",
      adminPassword: key,
      timeoutMs: 90_000,
    }),
  detectSwingsForUpload: (key, uploadId) =>
    // Multi-swing wizard: audio + motion swing detection only — no
    // Claude calls. Returns the list of swing windows (start_frame
    // / end_frame / address_frame / impact_frame per swing).
    request(`/api/admin/long-uploads/${uploadId}/detect-swings`, {
      method: "POST",
      adminPassword: key,
      timeoutMs: 90_000,
    }),
  getLongUploadFrame: (key, uploadId, frame, which = "tee",
                      impactFrame = null) =>
    // `which` picks the camera. The END frame is a green-camera call --
    // it is where the produced clip stops, and by then the cut is on the
    // green -- so that one asks for "green". Passing impactFrame lets the
    // server work out where produce would end the clip, which needs the
    // tee->green offset it alone holds.
    request(
      `/api/admin/long-uploads/${uploadId}/frame?frame=${frame}`
      + `&which=${encodeURIComponent(which)}`
      + (impactFrame != null ? `&impact_frame=${impactFrame}` : ""), {
      adminPassword: key,
      timeoutMs: 20_000,
    }),
  mapLandingToTee: (key, uploadId, payload = {}) =>
    // The other direction: a green pixel -> where it sits in the tee
    // frame, so the landing can be drawn (and grabbed) on the tee map.
    request(`/api/admin/long-uploads/${uploadId}/landing-from-tee`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  landingFromTee: (key, uploadId, payload = {}) =>
    // A point dragged in the TEE view -> the green pixel it means.
    // The landing is stored in green pixels; the tee view is only the
    // easier place to say where it went.
    request(`/api/admin/long-uploads/${uploadId}/landing-from-tee`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  saveEditMetrics: (key, uploadId, patch) =>
    request(`/api/admin/long-uploads/${uploadId}/edit-metrics`, {
      method: "POST",
      body: patch,
      adminPassword: key,
    }),
  uploadsInFlight: (key) =>
    // Clips a Pi is part-way through sending, with the bytes the server
    // is actually holding. The difference between "not sent" and "90%
    // there" used to require an SSH session.
    request(`/api/admin/uploads-in-flight`, { adminPassword: key }),
  wizardProduce: (key, uploadId, payload = {}) =>
    // THE edit wizard's produce: stages 4-8 from the operator's ball and
    // impact frame. Returns as soon as the job is queued -- the work runs
    // on the server and the production card polls its progress -- so the
    // wizard can close instead of holding a modal open for minutes.
    request(`/api/admin/long-uploads/${uploadId}/wizard-produce`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  renderWizardTracer: (key, uploadId, overrides = {}) =>
    // Heavy: runs the full ai-trace pipeline (address + handedness +
    // impact + ball-track + tracer render). Bump timeout to a few
    // minutes so we don't fall over on cold starts.
    request(`/api/admin/long-uploads/${uploadId}/render-tracer`, {
      method: "POST",
      body: overrides,
      adminPassword: key,
      timeoutMs: 5 * 60_000,
    }),
  renderWizardTracerFast: (key, uploadId, payload = {}) =>
    // cv2-only: merges manual_positions into the cached ball_track
    // and re-renders the tracer overlay. No Claude calls.
    //
    // NINETY SECONDS, NOT FIVE MINUTES. This is a PREVIEW overlay —
    // the produce that follows draws its own tracer from the same
    // points — and the caller treats a failure as "no preview", not
    // as a failed save. Five minutes of waiting bought nothing: on
    // upload 1762 the client aborted at exactly 300s (a 499 in the
    // logs), the save threw, and the produce that should have come
    // next was never called. Five minutes of nothing, no clip, and
    // no error the operator could see.
    request(`/api/admin/long-uploads/${uploadId}/render-tracer-fast`, {
      method: "POST",
      body: payload,
      adminPassword: key,
      timeoutMs: 90_000,
    }),
  finalizeWizardVideo: (key, uploadId, payload = {}) =>
    request(`/api/admin/long-uploads/${uploadId}/finalize`, {
      method: "POST",
      body: payload,
      adminPassword: key,
      timeoutMs: 2 * 60_000,
    }),
  scanPlotRegion: (key, uploadId, payload = {}) =>
    // Frame-diff deep scan of a zoomed region — returns every motion
    // blob as a plottable dot. Decodes real video, so give it time.
    request(`/api/admin/long-uploads/${uploadId}/scan-region`, {
      method: "POST",
      body: payload,
      adminPassword: key,
      timeoutMs: 3 * 60_000,
    }),
  // The green camera's view mapped onto the tee camera's. Fitted from
  // features clicked in both frames; stored on the tee camera, so one
  // calibration aims every swing that camera ever records.
  getViewMap: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/view-map`, {
      adminPassword: key,
    }),
  saveViewMap: (key, uploadId, payload = {}) =>
    request(`/api/admin/long-uploads/${uploadId}/view-map`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  // ---- Closest to the pin: measure by hand ----
  // The produce path measures on its own when the green camera is
  // calibrated AND a pin is marked on it. These are the way in when it
  // could not: the operator clicks the pin and the ball on the green
  // frame and the same homography turns the two pixels into feet.
  getDistanceState: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/distance`, {
      adminPassword: key,
    }),
  detectPin: (key, uploadId, refresh = false) =>
    // Where the flagstick is in THIS clip's own footage. The pin moves
    // daily, so the position stored against the hole is stale the
    // moment the cup is re-cut; this asks the picture instead.
    request(
      `/api/admin/long-uploads/${uploadId}/distance/detect-pin`
      + (refresh ? "?refresh=1" : ""),
      { adminPassword: key },
    ),
  previewDistance: (key, uploadId, pin, ball) =>
    // Called as the marker is dragged, so the number tracks the click
    // instead of only appearing on save. Writes nothing.
    request(
      `/api/admin/long-uploads/${uploadId}/distance/preview`
      + `?pin_x=${pin[0]}&pin_y=${pin[1]}`
      + `&ball_x=${ball[0]}&ball_y=${ball[1]}`,
      { adminPassword: key },
    ),
  saveDistance: (key, uploadId, payload = {}) =>
    // { slot, pin_green, ball_green, stamp } — stamp burns the plate
    // into the finished clip, and is refused if one is already there.
    request(`/api/admin/long-uploads/${uploadId}/distance`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  // This hole's detector gates: the spec, the defaults, what is in
  // force and which of those an operator set. Keyed per camera pair and
  // hole, so tuning one hole cannot reach another.
  // THE GATES THAT WILL CUT THIS UPLOAD, resolved for the tee box
  // that fired it. Different question from getGateTuning, which
  // answers what the HOLE has stored: only one of "audio_min_ratio"
  // and "audio_min_ratio@1" is going to cut this clip, and working
  // out which by eye is how a cut gets verified at a ratio the
  // cutter would never run at.
  getAudioGates: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/audio-gates`,
            { adminPassword: key }),

  getGateTuning: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/gate-tuning`, {
      adminPassword: key,
    }),
  // {gates: {name: number | null}} — null clears one back to the
  // default, {} clears the hole.
  // `cutter` is which detector PRODUCTION narrows the ascent sweep
  // with on this hole -- the same five Test Cut can run, plus "auto"
  // (today's behaviour) and "none". Filed with the gates because the
  // audio cutter is tuned by them. Omit it to leave the choice alone;
  // gates and cutter can each be saved without clearing the other.
  // `merge` keeps every gate the body does not mention — for an
  // editor that shows only one FAMILY of gates. Without it a save
  // about audio threw away the hole's ascent cone and ball contrast.
  setGateTuning: (key, uploadId, gates, cutter, merge) =>
    request(`/api/admin/long-uploads/${uploadId}/gate-tuning`, {
      method: "POST",
      body: {
        gates,
        ...(cutter === undefined ? {} : { cutter }),
        ...(merge ? { merge: true } : {}),
      },
      adminPassword: key,
    }),
  saveTeeSpot: (key, uploadId, payload = {}) =>
    // Where the golfer hits from, in GREEN pixels, stored against the
    // hole. The far anchor of the green view's arc tool. No history,
    // unlike the pin: a tee box does not move overnight.
    request(`/api/admin/long-uploads/${uploadId}/tee-spot`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  saveHolePin: (key, uploadId, payload = {}) =>
    // The flagstick, in GREEN pixels, stored against the hole. Mapped
    // to the tee on demand so re-calibrating fixes the target too.
    request(`/api/admin/long-uploads/${uploadId}/hole-pin`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  tracerShape: (key, uploadId, payload = {}) =>
    // The polyline the tracer WOULD be drawn along for a given aim
    // point and apex lift — the renderer's own function, so what the
    // editor shows is what gets rendered. Arithmetic over a track
    // already in hand: no video is opened.
    request(`/api/admin/long-uploads/${uploadId}/tracer-shape`, {
      method: "POST",
      body: payload,
      adminPassword: key,
      timeoutMs: 30_000,
    }),
  greenFlight: (key, uploadId, payload = {}) =>
    // The ball's chain of frames coming down on the green camera — the
    // same search produce runs before drawing its comet. Decodes about
    // a second of video, so it is quick but not instant.
    request(`/api/admin/long-uploads/${uploadId}/green-flight`, {
      method: "POST",
      body: payload,
      adminPassword: key,
      timeoutMs: 90_000,
    }),
  greenCrawl: (key, uploadId, payload = {}) =>
    // The crawl, run backwards from a point on the green, returning
    // both its linked chain AND every candidate it weighed — the
    // second is the point: the operator is the filter here, and
    // seeing the ball sitting among the dots the crawl refused is
    // what separates "never detected" from "detected and not taken".
    // Deep-zooms several blocks of video, so it is slow.
    request(`/api/admin/long-uploads/${uploadId}/green-crawl`, {
      method: "POST",
      body: payload,
      adminPassword: key,
      timeoutMs: 5 * 60_000,
    }),
  mapLanding: (key, uploadId, payload = {}) =>
    request(`/api/admin/long-uploads/${uploadId}/map-landing`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  commitWizardClip: (key, uploadId, payload = {}) =>
    // payload.clip_id targets a specific produced clip — required on
    // multi-swing uploads or the backend updates the most recent clip.
    request(`/api/admin/long-uploads/${uploadId}/commit`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  mirrorFromProd: (key) =>
    request(`/api/admin/mirror-from-prod`, { method: "POST", adminPassword: key }),
  mirrorFromProdStatus: (key) =>
    request(`/api/admin/mirror-from-prod/status`, { adminPassword: key }),
  produceDebug: (key, uploadId, analyzeOnly = false) =>
    request(
      `/api/admin/long-uploads/${uploadId}/produce-debug${
        analyzeOnly ? "?analyze_only=true" : ""
      }`,
      { method: "POST", adminPassword: key },
    ),
  // Debug2/Debug3 START a background run and return immediately; the work
  // arrives via the matching *Status poll. They used to run inside the
  // request, which overran Replit's proxy timeout: the connection was
  // dropped (a 502 page) and the request retried from the top, so one
  // button press ran pose four times and never finished.
  debug2: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/debug2`, {
      method: "POST",
      adminPassword: key,
    }),

  debug2Status: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/debug2/status`, {
      adminPassword: key,
    }),

  debug3: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/debug3`, {
      method: "POST",
      adminPassword: key,
    }),

  debug3Status: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/debug3/status`, {
      adminPassword: key,
    }),

  // Ball scan — what SAT still and looked like a ball, and between
  // which frames. The only detector here that is not built on motion,
  // because a resting ball does not move.
  ballScan: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ball-scan`, {
      method: "POST",
      adminPassword: key,
    }),

  ballScanStatus: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ball-scan/status`, {
      adminPassword: key,
    }),

  // The hitting area on its own, with a frame to draw it on. Separate
  // from any scan: drawing the box is what you do BEFORE running one.
  getTeeBox: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/tee-box`, {
      adminPassword: key,
    }),

  // Scan, then trace every candidate that sat long enough to be a ball.
  ballScanProduce: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ball-scan/produce`, {
      method: "POST",
      adminPassword: key,
    }),

  ballScanProduceStatus: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ball-scan/produce/status`, {
      adminPassword: key,
    }),

  // The other way round: find every ball LEAVING the tee, and work back
  // to where it was sitting. A shoe never leaves.
  ascentProduce: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ascent-produce`, {
      method: "POST",
      adminPassword: key,
    }),

  ascentProduceStatus: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ascent-produce/status`, {
      adminPassword: key,
    }),

  // The same two stages, stopped before the one that writes clips.
  ascentFind: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ascent-find`, {
      method: "POST",
      adminPassword: key,
    }),

  ascentFindStatus: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/ascent-find/status`, {
      adminPassword: key,
    }),

  // Swing test — the ball-departure detector on its own. Same
  // start-then-poll shape as Debug2/Debug3, for the same proxy-timeout
  // reason.
  swingTest: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/swing-test`, {
      method: "POST",
      adminPassword: key,
    }),

  swingTestStatus: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/swing-test/status`, {
      adminPassword: key,
    }),

  // The ball search area for one hole on one day. Drawn once each
  // morning per hole; pass roi: null to clear it.
  setTeeBox: (key, courseId, { hole, day, roi }) =>
    request(`/api/admin/courses/${courseId}/tee-box`, {
      method: "POST",
      body: { hole, day, roi },
      adminPassword: key,
    }),

  // Build the clip the swing test described: tee tracer, cut to green
  // 1s before the landing, 3s of green, then the usual graphics.
  swingTestProduce: (key, uploadId, departure = 0) =>
    request(`/api/admin/long-uploads/${uploadId}/swing-test/produce`, {
      method: "POST",
      body: { departure },
      adminPassword: key,
    }),

  // Why was the ball at this pixel not found? Runs the real gates and
  // names the one that rejected it.
  diagnoseBall: (key, uploadId, { x, y }) =>
    request(`/api/admin/long-uploads/${uploadId}/diagnose-ball`, {
      method: "POST",
      body: { x, y },
      adminPassword: key,
    }),

  // Measure how big a ball is on this hole, from a click on one. Per
  // hole, not per day: the ball moves, the camera does not.
  calibrateBall: (key, uploadId, { x, y }) =>
    request(`/api/admin/long-uploads/${uploadId}/calibrate-ball`, {
      method: "POST",
      body: { x, y },
      adminPassword: key,
    }),
  emailStatus: (key) =>
    request("/api/admin/email-status", { adminPassword: key }),
  emailSendTemplates: (key, to) =>
    // Sends one of each template. Real clip attachments make this slow.
    request("/api/admin/email-send-templates", {
      method: "POST",
      body: { to },
      adminPassword: key,
      timeoutMs: 3 * 60_000,
    }),
  produceDebugStatus: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/produce-debug/status`, {
      adminPassword: key,
    }),
  setBallRoi: (key, courseId, roi) =>
    request(`/api/admin/courses/${courseId}/ball-roi`, {
      method: "POST",
      adminPassword: key,
      body: { roi },
    }),
  rescanBall: (key, uploadId) =>
    request(`/api/admin/long-uploads/${uploadId}/rescan-ball`, {
      method: "POST",
      adminPassword: key,
      timeoutMs: 120000,
    }),
  processLongUploadSegment: (
    key,
    uploadId,
    { holeNumber, startSec, endSec, aiTracerModel },
  ) =>
    // Synchronous endpoint that runs the full per-segment pipeline
    // (real cut + AI tracer + composite + VideoClip row) on ONE
    // detected window. Typically 30-90 s; allow up to 5 min before
    // timing out so the request doesn't fall over on slow encoders.
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open(
        "POST",
        `${API_BASE}/api/admin/long-uploads/${uploadId}/process-segment`,
      );
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.timeout = 5 * 60 * 1000;
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.ontimeout = () => reject(new Error("timed out after 5 min"));
      const fd = new FormData();
      fd.append("hole_number", String(holeNumber));
      fd.append("start_sec", String(startSec));
      fd.append("end_sec", String(endSec));
      if (aiTracerModel) fd.append("ai_tracer_model", aiTracerModel);
      xhr.send(fd);
    }),
  testCutLongUpload: (key, uploadId, detector = "motion", opts = {}) =>
    // Form-encoded POST so we get FastAPI's Form(...) parsing without
    // needing the JSON path in request().
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open(
        "POST",
        `${API_BASE}/api/admin/long-uploads/${uploadId}/test-cut`,
      );
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      const fd = new FormData();
      fd.append("detector", detector);
      if (opts.verifySwings) {
        fd.append("verify_swings", "true");
        fd.append("verify_window_sec",
          String(opts.verifyWindowSec != null ? opts.verifyWindowSec : 0.5));
        // Only send it when it is ON: the server defaults to the old
        // heat-only question, and an older server that has never
        // heard of the field also asks the old question. Both ends
        // agree without the field, which is what makes it safe to
        // deploy either side first.
        if (opts.judgeWithFrames === true) {
          fd.append("judge_with_frames", "true");
        }
      }
      if (opts.audioMaxAttackMs != null) {
        fd.append("audio_max_attack_ms", String(opts.audioMaxAttackMs));
      }
      if (opts.verifyRefractorySec != null) {
        fd.append("verify_refractory_sec", String(opts.verifyRefractorySec));
      }
      if (opts.audioMinSeparationSec != null) {
        fd.append("audio_min_separation_sec",
          String(opts.audioMinSeparationSec));
      }
      if (opts.audioMinPeakRatio != null) {
        fd.append("audio_min_peak_ratio", String(opts.audioMinPeakRatio));
      }
      // THE LAG, FOR THIS RUN ONLY. Sent only when the box has
      // something in it: empty means "the hole's own gate", and an
      // older server that has never heard of the field behaves the
      // same way, so either end can deploy first.
      if (opts.audioLagSec != null && String(opts.audioLagSec).trim()) {
        fd.append("audio_lag_sec", String(opts.audioLagSec).trim());
      }
      // Only when asked: an older server has never heard of it and
      // behaves as if it were off, which is the same answer.
      if (opts.audio1Hf) fd.append("audio1_hf", "true");
      // The rig's knobs go up under the rig's own names, so what is
      // dialled in here can be copied into the Pi's config.yaml
      // verbatim instead of translated.
      Object.entries(opts.pi || {}).forEach(([k, v]) => {
        if (v != null && v !== "") fd.append(`pi_${k}`, String(v));
      });
      // Test-only zones, as fractions. Sent with the request and stored
      // nowhere: the camera's own boxes are untouched.
      if (Array.isArray(opts.piZones) && opts.piZones.length > 0) {
        fd.append("pi_zones_json", JSON.stringify(opts.piZones));
      }
      if (opts.piKnownSwings) {
        fd.append("pi_known_swings", String(opts.piKnownSwings));
      }
      if (opts.piCompareSignals) fd.append("pi_compare_signals", "true");
      if (opts.motionRatio != null) {
        fd.append("motion_ratio", String(opts.motionRatio));
      }
      if (opts.combinedPairWindowSec != null) {
        fd.append(
          "combined_pair_window_sec",
          String(opts.combinedPairWindowSec),
        );
      }
      if (opts.cutClips === false) {
        fd.append("cut_clips", "false");
      }
      xhr.send(fd);
    }),
  retryTracer: (key, clipId, { sensitivity } = {}) =>
    // Tracer can run ~1-3 min on long clips. Time out at 4 min so the
    // UI doesn't spin forever if the server hangs or gets killed.
    // Optional `sensitivity` multiplier (>1 = looser, <1 = stricter)
    // gets sent as a form param.
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/admin/clips/${clipId}/retry-tracer`);
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.timeout = 240_000;
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.ontimeout = () => reject(new Error("timed out after 4 min"));
      // Always send sensitivity (default 1.0) — FastAPI's multipart
      // parser rejects an empty body with "There was an error parsing
      // the body".
      const fd = new FormData();
      fd.append("sensitivity", String(sensitivity ?? 1.0));
      xhr.send(fd);
    }),
  audioImpactFrame: (key, clipId, { minRatio = 25 } = {}) =>
    // Synchronous, cheap (~1-2 s): runs only the audio impact detector
    // and grabs the matching frame as a JPG. Test harness for swapping
    // the AI impact-pick / refine steps out of the production tracer.
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open(
        "POST",
        `${API_BASE}/api/admin/clips/${clipId}/audio-impact-frame`,
      );
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.timeout = 30_000;
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.ontimeout = () => reject(new Error("timed out after 30 s"));
      const fd = new FormData();
      fd.append("min_ratio", String(minRatio));
      xhr.send(fd);
    }),
  aiTrace: (key, clipId, modelOrOpts) => {
    // Five Claude steps: address, handedness, rough impact, refined
    // impact, ball-track. The track step is up to 60 parallel calls
    // and dominates wall time (~30-60 s on a typical swing). Cap at
    // 5 min so we don't time out the UI mid-track. Optional `model`
    // overrides the backend default for per-clip A/B testing.
    //
    // Backwards-compatible signature: pass a string for just the
    // model, or an object for model + manual-override params:
    //   { model, impactFrameOverride, ballTrackMaxFrames,
    //     ballAtRestX, ballAtRestY, manualBallPositions }
    // `manualBallPositions` is an array of {frame, x, y} in NATIVE
    // pixel coords of the source video.
    const opts =
      typeof modelOrOpts === "string"
        ? { model: modelOrOpts }
        : modelOrOpts || {};
    const qs = opts.model ? `?model=${encodeURIComponent(opts.model)}` : "";
    const hasOverrides =
      opts.impactFrameOverride != null ||
      opts.ballTrackMaxFrames != null ||
      opts.ballAtRestX != null ||
      opts.ballAtRestY != null ||
      (opts.manualBallPositions && opts.manualBallPositions.length > 0) ||
      (opts.handednessOverride && opts.handednessOverride !== "auto");

    // Fast path: no overrides → use the existing JSON request helper.
    if (!hasOverrides) {
      return request(`/api/admin/clips/${clipId}/ai-trace${qs}`, {
        method: "POST",
        adminPassword: key,
        timeoutMs: 300_000,
      });
    }

    // Override path: hand-roll XHR with multipart FormData so the
    // backend's Form(...) params parse cleanly.
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/admin/clips/${clipId}/ai-trace${qs}`);
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.timeout = 300_000;
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.ontimeout = () => reject(new Error("timed out after 5 min"));
      const fd = new FormData();
      if (opts.impactFrameOverride != null) {
        fd.append("impact_frame_override", String(opts.impactFrameOverride));
      }
      if (opts.ballTrackMaxFrames != null) {
        fd.append("ball_track_max_frames", String(opts.ballTrackMaxFrames));
      }
      if (opts.ballAtRestX != null) {
        fd.append("ball_at_rest_x", String(opts.ballAtRestX));
      }
      if (opts.ballAtRestY != null) {
        fd.append("ball_at_rest_y", String(opts.ballAtRestY));
      }
      if (opts.manualBallPositions && opts.manualBallPositions.length > 0) {
        fd.append(
          "manual_ball_positions_json",
          JSON.stringify(opts.manualBallPositions),
        );
      }
      if (opts.handednessOverride && opts.handednessOverride !== "auto") {
        fd.append("handedness_override", opts.handednessOverride);
      }
      xhr.send(fd);
    });
  },
  listParticipants: (key, params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") qs.set(k, v);
    });
    return request(`/api/admin/participants${qs.toString() ? `?${qs}` : ""}`, {
      adminPassword: key,
    });
  },
  participantClips: (key, id) =>
    request(`/api/admin/participants/${id}/clips`, { adminPassword: key }),
  assignClip: (key, clipId, participantId) =>
    request(
      `/api/admin/clips/${clipId}/assign?participant_id=${participantId}`,
      {
        method: "POST",
        adminPassword: key,
      },
    ),
  uploadClip: (key, formData, onProgress) =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/admin/clips/upload`);
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onProgress)
          onProgress(Math.round((e.loaded / e.total) * 100));
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.send(formData);
    }),
  longUploadClips: (key, formData, onProgress) =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/admin/clips/long-upload`);
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onProgress)
          onProgress(Math.round((e.loaded / e.total) * 100));
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.send(formData);
    }),
  // Simple upload backing /admin/upload — saves files, creates a
  // queued LongVideoUpload row, does NOT start processing.
  quickUploadVideos: (key, formData, onProgress) =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/admin/clips/quick-upload`);
      xhr.setRequestHeader("X-Admin-Password", key);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onProgress)
          onProgress(Math.round((e.loaded / e.total) * 100));
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch (e) {
            reject(e);
          }
        } else {
          reject(new Error(`${xhr.status}: ${xhr.responseText}`));
        }
      };
      xhr.onerror = () => reject(new Error("network error"));
      xhr.send(formData);
    }),
  resendGallery: (key, id) =>
    request(`/api/admin/participants/${id}/resend-gallery`, {
      method: "POST",
      adminPassword: key,
    }),
  sendThanks: (key, id, force = false) =>
    request(
      `/api/admin/participants/${id}/send-thanks${force ? "?force=true" : ""}`,
      {
        method: "POST",
        adminPassword: key,
      },
    ),
  refundParticipant: (key, id) =>
    request(`/api/admin/participants/${id}/refund`, {
      method: "POST",
      adminPassword: key,
    }),
  sendNoClips: (key, id, refund = true) =>
    request(
      `/api/admin/participants/${id}/no-clips${refund ? "" : "?refund=false"}`,
      {
        method: "POST",
        adminPassword: key,
      },
    ),
  listClaims: (key) => request(`/api/admin/claims`, { adminPassword: key }),
  setClaimStatus: (key, id, status) =>
    request(`/api/admin/claims/${id}/status?status=${status}`, {
      method: "POST",
      adminPassword: key,
    }),
  listReviews: (key) =>
    request(`/api/admin/reviews`, { adminPassword: key }),
  setReviewPublished: (key, id, published) =>
    request(`/api/admin/reviews/${id}/publish?published=${published}`, {
      method: "POST",
      adminPassword: key,
    }),
  sendTestEmail: (key, payload) =>
    request(`/api/admin/test-email`, {
      method: "POST",
      body: payload,
      adminPassword: key,
    }),
  listHIO: (key, status) =>
    request(`/api/admin/hio${status ? `?status=${status}` : ""}`, {
      adminPassword: key,
    }),
  hioDetail: (key, id) =>
    request(`/api/admin/hio/${id}`, { adminPassword: key }),
  hioDecide: (key, id, action, reviewer, note) =>
    request(`/api/admin/hio/${id}/decision`, {
      method: "POST",
      body: { action, reviewer, note },
      adminPassword: key,
    }),
  courseQrUrl: (token) => `${API_BASE}/api/public/courses/${token}/qr.png`,
  simulateRound: (key, teeTimeId, includeHio) =>
    request(`/api/webhooks/debug/simulate-round`, {
      method: "POST",
      body: { tee_time_id: teeTimeId, include_hio: includeHio },
      adminPassword: key,
    }),
};

export { API_BASE };
