/* Copyright (c) 2026, NDV and contributors. For license information, please see license.txt */
(function () {
	"use strict";
	const API = "/api/method/biometric_integration.biometric_integration.mobile.api.";
	const body = document.body;
	const csrf = body.dataset.csrf || "";
	const loggedIn = body.dataset.loggedIn === "1";
	const enrolToken = new URLSearchParams(location.search).get("enrol");
	const $ = (id) => document.getElementById(id);

	// ---- language --------------------------------------------------------------------------
	const LANGS = { en: "English", ar: "العربية", hi: "हिन्दी", ur: "اردو" };
	const RTL = { ar: true, ur: true };
	// The server has already translated the page text (Frappe _() and the desk's Translation list) into
	// window.PUNCH_I18N for the language in ?lang=. With no ?lang= we pick one once and reload.
	const DICT = window.PUNCH_I18N || {};
	const params = new URLSearchParams(location.search);
	const lang = LANGS[params.get("lang")] ? params.get("lang") : "en";
	const t = (text, ...args) => {
		let out = DICT[text] || text;
		args.forEach((a, i) => { out = out.split("{" + i + "}").join(a); });
		return out;
	};
	// The punch page itself, keeping the chosen language (and dropping the one-time enrolment token).
	function punchUrl() { return "/punch" + (lang === "en" ? "" : "?lang=" + lang); }
	function switchLanguage(code) {
		try { localStorage.setItem("punch_lang", code); } catch (e) { /* storage blocked */ }
		const next = new URLSearchParams(location.search);
		if (code === "en") next.delete("lang"); else next.set("lang", code);
		const q = next.toString();
		location.replace(location.pathname + (q ? "?" + q : ""));
	}
	function applyLanguage() {
		document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
		document.querySelectorAll("[data-i18n-ph]").forEach((el) => { el.placeholder = t(el.dataset.i18nPh); });
	}

	// ---- helpers ---------------------------------------------------------------------------
	const b64uToBuf = (s) => {
		s = s.replace(/-/g, "+").replace(/_/g, "/");
		s += "=".repeat((4 - (s.length % 4)) % 4);
		return Uint8Array.from(atob(s), (c) => c.charCodeAt(0)).buffer;
	};
	const bufToB64u = (buf) => {
		let s = "";
		new Uint8Array(buf).forEach((b) => (s += String.fromCharCode(b)));
		return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
	};

	async function call(method, args) {
		const headers = { "Content-Type": "application/json", Accept: "application/json" };
		if (csrf) headers["X-Frappe-CSRF-Token"] = csrf;
		const payload = Object.assign({ lang: lang }, args || {});
		const res = await fetch(API + method, { method: "POST", headers, body: JSON.stringify(payload), credentials: "same-origin" });
		let data = {};
		try { data = await res.json(); } catch (e) { /* not JSON */ }
		if (res.status === 429) return { ok: false, message: t("Too many tries. Wait a minute and try again.") };
		if (!res.ok || !data.message) return { ok: false, message: t("Something went wrong. Try again, or ask HR.") };
		return data.message;
	}

	const views = ["loading", "off", "enrol", "punch", "request", "history", "result"];
	function show(name) { views.forEach((v) => ($("view-" + v).hidden = v !== name)); }
	function showResult(kind, head, text, offerRequest) {
		const el = $("result");
		el.className = "result " + kind;
		el.innerHTML = "";
		const h = document.createElement("div"); h.className = "head"; h.textContent = head;
		const p = document.createElement("div"); p.textContent = text || "";
		el.append(h, p);
		$("request-link").hidden = !(offerRequest && noGpsRequests);
		show("result");
	}
	const supported = () => !!(window.PublicKeyCredential && navigator.credentials && window.isSecureContext);
	let noGpsRequests = false;
	let locBlocked = false;

	function locate() {
		return new Promise((resolve, reject) => {
			if (!navigator.geolocation) return reject(new Error("no-geolocation"));
			navigator.geolocation.getCurrentPosition(resolve, reject, { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 });
		});
	}
	function locationMessage(err) {
		if (err && err.code === 1) return t("Location is blocked. Allow location for this site in your phone settings, then try again.");
		return t("Could not get your location. Move to an open area and try again.");
	}
	function assertionPayload(cred) {
		const r = cred.response;
		return {
			id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
			response: {
				clientDataJSON: bufToB64u(r.clientDataJSON),
				authenticatorData: bufToB64u(r.authenticatorData),
				signature: bufToB64u(r.signature),
				userHandle: r.userHandle ? bufToB64u(r.userHandle) : null,
			},
		};
	}
	// What this browser says about itself, so the server can tell a phone from a laptop.
	const deviceHint = () => ({
		touch_points: navigator.maxTouchPoints || 0,
		ua_mobile: navigator.userAgentData && typeof navigator.userAgentData.mobile === "boolean" ? navigator.userAgentData.mobile : null,
	});
	const requestOptions = (o) => Object.assign({}, o, { challenge: b64uToBuf(o.challenge), allowCredentials: [] });

	// Ask the browser up front whether location is already blocked, so nobody unlocks their phone for nothing.
	function watchLocationPermission() {
		if (!navigator.permissions || !navigator.permissions.query) return;
		navigator.permissions.query({ name: "geolocation" }).then((st) => {
			const apply = () => {
				locBlocked = st.state === "denied";
				$("loc-blocked").hidden = !locBlocked;
				$("loc-request").hidden = !(locBlocked && noGpsRequests);
			};
			apply();
			st.onchange = apply;
		}).catch(() => { /* not supported: the punch will tell us */ });
	}

	// A prefetched, single-use challenge for one kind of ceremony (punch, door, history).
	function challengeSlot(method, onReady) {
		const slot = { options: null, at: 0, timer: null };
		slot.fetch = async function () {
			const r = await call(method);
			if (r.ok) { slot.options = r.options; slot.at = Date.now(); if (onReady) onReady(); }
			else $("hint").textContent = r.message;
			clearTimeout(slot.timer);
			slot.timer = setTimeout(slot.fetch, 80000);
		};
		slot.take = function () {
			if (!slot.options || Date.now() - slot.at > 110000) return null;
			const o = slot.options; slot.options = null; return o;
		};
		return slot;
	}

	// ---- enrolment -------------------------------------------------------------------------
	let enrolOptions = null, enrolTimer = null;

	function wireEnrol(startMethod, finishMethod, finishArgs) {
		const consent = $("consent-ok"), btn = $("enrol-btn");
		const refresh = async () => {
			btn.disabled = true;
			const r = await call(startMethod, finishArgs.start);
			if (!r.ok) { showResult("bad", t("Cannot set up"), r.message); return; }
			enrolOptions = r.options;
			$("who").textContent = r.employee_name || "";
			$("consent").textContent = r.consent ? r.consent.text : $("consent").textContent;
			btn.disabled = false;
			clearTimeout(enrolTimer);
			enrolTimer = setTimeout(() => { enrolOptions = null; btn.disabled = true; if (consent.checked) refresh(); }, 100000);
		};
		consent.addEventListener("change", () => { if (consent.checked) refresh(); else { btn.disabled = true; enrolOptions = null; } });
		btn.addEventListener("click", () => {
			if (!enrolOptions) return;
			const o = enrolOptions; enrolOptions = null; btn.disabled = true;
			const publicKey = Object.assign({}, o, {
				challenge: b64uToBuf(o.challenge),
				user: Object.assign({}, o.user, { id: b64uToBuf(o.user.id) }),
				excludeCredentials: (o.excludeCredentials || []).map((c) => Object.assign({}, c, { id: b64uToBuf(c.id) })),
			});
			// navigator.credentials.create must run inside this click, before any await
			navigator.credentials.create({ publicKey }).then(async (cred) => {
				const response = {
					clientDataJSON: bufToB64u(cred.response.clientDataJSON),
					attestationObject: bufToB64u(cred.response.attestationObject),
					transports: cred.response.getTransports ? cred.response.getTransports() : [],
				};
				const payload = { id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type, response };
				const r = await call(finishMethod, Object.assign({ credential: JSON.stringify(payload), device_label: $("label").value || t("Phone"), consent: 1 }, finishArgs.finish));
				if (r.ok) { showResult("ok", t("Phone ready"), r.message); history.replaceState(null, "", punchUrl()); }
				else showResult("bad", t("Could not set up"), r.message);
			}).catch((e) => {
				showResult("bad", t("Cancelled"), e && e.name === "InvalidStateError" ? t("This phone is already set up.") : t("Setting up was cancelled or failed. Try again."));
			});
		});
		show("enrol");
	}

	// ---- punching, door, history, request --------------------------------------------------
	let punchSlot, doorSlot, historySlot;

	function wirePunch(doors) {
		const btn = $("punch-btn");
		punchSlot = challengeSlot("punch_options", () => { btn.disabled = false; $("hint").textContent = ""; $("send-request").disabled = false; });
		btn.addEventListener("click", () => {
			if (locBlocked) { showResult("bad", t("No location"), locationMessage({ code: 1 }), true); return; }
			const o = punchSlot.take();
			if (!o) { $("hint").textContent = t("Getting ready. Tap again."); btn.disabled = true; punchSlot.fetch(); return; }
			btn.disabled = true;
			// navigator.credentials.get must run inside this click, before any await
			navigator.credentials.get({ publicKey: requestOptions(o) }).then(async (cred) => {
				let pos;
				try { pos = await locate(); } catch (e) { showResult("bad", t("No location"), locationMessage(e), true); return; }
				const res = await call("punch_submit", {
					credential: JSON.stringify(assertionPayload(cred)),
					latitude: pos.coords.latitude, longitude: pos.coords.longitude, accuracy: pos.coords.accuracy,
					client_time: new Date().toISOString(), ...deviceHint(),
				});
				if (res.ok) showResult("ok", res.employee_name ? t("Welcome, {0}", res.employee_name) : t("Done"), res.message);
				else if (res.status === "Pending Review") showResult("review", t("Sent for review"), res.message);
				else showResult("bad", t("Not recorded"), res.message, true);
			}).catch(() => {
				$("hint").textContent = t("Cancelled. Tap Punch to try again.");
				punchSlot.fetch();
			});
		});

		$("again-btn").addEventListener("click", () => backToPunch());
		const openRequest = () => { $("reason").value = ""; show("request"); punchSlot.fetch(); };
		$("request-link").addEventListener("click", openRequest);
		$("loc-request").addEventListener("click", openRequest);
		$("request-back").addEventListener("click", () => backToPunch());
		$("history-back").addEventListener("click", () => backToPunch());

		// GPS did not work: confirm with the passkey, say why, HR decides
		const send = $("send-request");
		send.addEventListener("click", () => {
			const reason = $("reason").value.trim();
			if (reason.length < 5) { $("reason").focus(); return; }
			const o = punchSlot.take();
			if (!o) { send.disabled = true; punchSlot.fetch(); return; }
			send.disabled = true;
			navigator.credentials.get({ publicKey: requestOptions(o) }).then(async (cred) => {
				const res = await call("punch_request", { credential: JSON.stringify(assertionPayload(cred)), reason: reason, client_time: new Date().toISOString(), ...deviceHint() });
				if (res.status === "Pending Review") showResult("review", t("Request sent"), res.message);
				else showResult("bad", t("Not recorded"), res.message);
			}).catch(() => { send.disabled = false; punchSlot.fetch(); });
		});

		// What happened lately
		historySlot = challengeSlot("history_options", () => { $("history-btn").disabled = false; });
		$("history-btn").addEventListener("click", () => {
			const o = historySlot.take();
			if (!o) { $("hint").textContent = t("Getting ready. Tap again."); $("history-btn").disabled = true; historySlot.fetch(); return; }
			$("history-btn").disabled = true;
			navigator.credentials.get({ publicKey: requestOptions(o) }).then(async (cred) => {
				const res = await call("my_history", { credential: JSON.stringify(assertionPayload(cred)) });
				if (!res.ok) { showResult("bad", t("Not recorded"), res.message); return; }
				renderHistory(res);
			}).catch(() => { $("hint").textContent = t("Cancelled. Tap Punch to try again."); historySlot.fetch(); });
		});

		if (doors) wireDoor();
		if (loggedIn) {
			$("session-only").hidden = false;
			$("add-phone").addEventListener("click", (e) => {
				e.preventDefault();
				$("enrol-intro").textContent = t("Add this phone to your account.");
				wireEnrol("add_my_phone_start", "add_my_phone_finish", { start: {}, finish: {} });
			});
		}
		show("punch");
		watchLocationPermission();
		punchSlot.fetch();
		historySlot.fetch();
	}

	function backToPunch() {
		show("punch");
		punchSlot.fetch(); historySlot.fetch();
		if (doorSlot) doorSlot.fetch();
	}

	function renderHistory(res) {
		const when = (s) => (s || "").slice(0, 16);
		const mark = (status) => ({ "Accepted": t("Accepted"), "Pending Review": t("Pending Review"), "Rejected": t("Rejected"), "Granted": t("Opened"), "Denied": t("Refused") }[status] || status);
		const box = $("history-list");
		box.innerHTML = "";
		const section = (title, rows, line) => {
			const h = document.createElement("h2"); h.className = "punch-sub"; h.textContent = title; box.appendChild(h);
			if (!rows.length) { const p = document.createElement("p"); p.className = "text-muted"; p.textContent = t("Nothing yet."); box.appendChild(p); return; }
			rows.forEach((r) => {
				const row = document.createElement("div"); row.className = "hist-row";
				const a = document.createElement("span"); a.textContent = when(r.time);
				const b = document.createElement("span"); b.className = "hist-" + String(r.status).toLowerCase().replace(/\s+/g, "-"); b.textContent = line(r);
				row.append(a, b); box.appendChild(row);
			});
		};
		section(t("Recent punches"), res.punches, (r) => mark(r.status) + (r.no_gps ? " (" + t("no GPS") + ")" : "") + (r.note ? ": " + r.note : ""));
		section(t("Recent door unlocks"), res.doors, (r) => (r.door || "") + " · " + mark(r.status));
		$("who").textContent = res.employee_name || "";
		show("history");
	}

	function wireDoor() {
		const btn = $("door-btn");
		btn.hidden = false;
		doorSlot = challengeSlot("door_options", () => { btn.disabled = false; });
		btn.addEventListener("click", () => {
			if (locBlocked) { showResult("bad", t("No location"), locationMessage({ code: 1 })); return; }
			const o = doorSlot.take();
			if (!o) { $("hint").textContent = t("Getting ready. Tap again."); btn.disabled = true; doorSlot.fetch(); return; }
			btn.disabled = true;
			navigator.credentials.get({ publicKey: requestOptions(o) }).then(async (cred) => {
				let pos;
				try { pos = await locate(); } catch (e) { showResult("bad", t("No location"), locationMessage(e)); return; }
				const res = await call("door_unlock", {
					credential: JSON.stringify(assertionPayload(cred)),
					latitude: pos.coords.latitude, longitude: pos.coords.longitude, accuracy: pos.coords.accuracy,
					client_time: new Date().toISOString(), ...deviceHint(),
				});
				if (res.ok) showResult("ok", t("Door open"), res.message);
				else showResult("bad", t("Door not opened"), res.message);
			}).catch(() => {
				$("hint").textContent = t("Cancelled. Tap Open a door to try again.");
				doorSlot.fetch();
			});
		});
		doorSlot.fetch();
	}

	// ---- start -----------------------------------------------------------------------------
	(async function init() {
		const picker = $("lang");
		Object.keys(LANGS).forEach((code) => { const o = document.createElement("option"); o.value = code; o.textContent = LANGS[code]; picker.appendChild(o); });
		picker.value = lang;
		picker.addEventListener("change", () => switchLanguage(picker.value));
		if (!params.has("lang")) {
			let saved = "";
			try { saved = localStorage.getItem("punch_lang") || ""; } catch (e) { /* storage blocked */ }
			const guess = (navigator.language || "en").slice(0, 2).toLowerCase();
			const pick = LANGS[saved] ? saved : (LANGS[guess] ? guess : "en");
			if (pick !== "en") { switchLanguage(pick); return; }
		}
		applyLanguage();

		if (!supported()) {
			showResult("bad", t("Not supported"), t("This needs a secure (https) page and a phone browser with passkeys. Update your browser and try again."));
			return;
		}
		const st = await call("status");
		if (!st.enabled) { show("off"); return; }
		noGpsRequests = !!st.no_gps_requests;
		$("consent").textContent = st.consent.text;
		if (enrolToken) {
			$("enrol-intro").textContent = t("Set up this phone to punch.");
			wireEnrol("enrol_start", "enrol_finish", { start: { token: enrolToken }, finish: { token: enrolToken } });
			// no punch screen is wired on this page, so Done has to leave it
			$("again-btn").addEventListener("click", () => { location.href = punchUrl(); });
		} else {
			wirePunch(!!st.doors);
		}
	})();
})();
