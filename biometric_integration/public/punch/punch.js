/* Copyright (c) 2026, NDV and contributors. For license information, please see license.txt */
(function () {
	"use strict";
	const API = "/api/method/biometric_integration.biometric_integration.mobile.api.";
	const body = document.body;
	const csrf = body.dataset.csrf || "";
	const loggedIn = body.dataset.loggedIn === "1";
	const enrolToken = new URLSearchParams(location.search).get("enrol");
	const $ = (id) => document.getElementById(id);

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
		const res = await fetch(API + method, { method: "POST", headers, body: JSON.stringify(args || {}), credentials: "same-origin" });
		let data = {};
		try { data = await res.json(); } catch (e) { /* not JSON */ }
		if (res.status === 429) return { ok: false, message: "Too many tries. Wait a minute and try again." };
		if (!res.ok || !data.message) return { ok: false, message: "Something went wrong. Try again, or ask HR." };
		return data.message;
	}

	const views = ["loading", "off", "enrol", "punch", "result"];
	function show(name) { views.forEach((v) => ($("view-" + v).hidden = v !== name)); }
	function showResult(kind, head, text) {
		const el = $("result");
		el.className = "result " + kind;
		el.innerHTML = "";
		const h = document.createElement("div"); h.className = "head"; h.textContent = head;
		const p = document.createElement("div"); p.textContent = text || "";
		el.append(h, p);
		show("result");
	}
	const supported = () => !!(window.PublicKeyCredential && navigator.credentials && window.isSecureContext);

	function locate() {
		return new Promise((resolve, reject) => {
			if (!navigator.geolocation) return reject(new Error("no-geolocation"));
			navigator.geolocation.getCurrentPosition(resolve, reject, { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 });
		});
	}
	function locationMessage(err) {
		if (err && err.code === 1) return "Location is blocked. Allow location for this site in your phone settings, then try again.";
		return "Could not get your location. Move to an open area and try again.";
	}

	// ---- enrolment -------------------------------------------------------------------------
	let enrolOptions = null, enrolTimer = null;

	function wireEnrol(startMethod, finishMethod, finishArgs) {
		const consent = $("consent-ok"), btn = $("enrol-btn");
		const refresh = async () => {
			btn.disabled = true;
			const r = await call(startMethod, finishArgs.start);
			if (!r.ok) { showResult("bad", "Cannot set up", r.message); return; }
			enrolOptions = r.options;
			$("who").textContent = r.employee_name || "";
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
				const r = await call(finishMethod, Object.assign({ credential: JSON.stringify(payload), device_label: $("label").value || "Phone", consent: 1 }, finishArgs.finish));
				if (r.ok) { showResult("ok", "Phone ready", r.message); history.replaceState(null, "", "/punch"); }
				else showResult("bad", "Could not set up", r.message);
			}).catch((e) => {
				showResult("bad", "Cancelled", e && e.name === "InvalidStateError" ? "This phone is already set up." : "Setting up was cancelled or failed. Try again.");
			});
		});
		show("enrol");
	}

	// ---- punching --------------------------------------------------------------------------
	let punchOptions = null, optionsAt = 0, optionsTimer = null;

	async function prefetchOptions() {
		const r = await call("punch_options");
		if (r.ok) { punchOptions = r.options; optionsAt = Date.now(); $("punch-btn").disabled = false; $("hint").textContent = ""; }
		else $("hint").textContent = r.message;
		clearTimeout(optionsTimer);
		optionsTimer = setTimeout(prefetchOptions, 80000);
	}

	// ---- opening a door --------------------------------------------------------------------
	let doorOptions = null, doorAt = 0, doorTimer = null;

	async function prefetchDoor() {
		const r = await call("door_options");
		if (r.ok) { doorOptions = r.options; doorAt = Date.now(); $("door-btn").disabled = false; }
		clearTimeout(doorTimer);
		doorTimer = setTimeout(prefetchDoor, 80000);
	}

	function wireDoor() {
		const btn = $("door-btn");
		btn.hidden = false;
		btn.addEventListener("click", () => {
			if (!doorOptions || Date.now() - doorAt > 110000) { $("hint").textContent = "Getting ready. Tap again."; btn.disabled = true; prefetchDoor(); return; }
			const o = doorOptions; doorOptions = null; btn.disabled = true;
			const publicKey = Object.assign({}, o, { challenge: b64uToBuf(o.challenge), allowCredentials: [] });
			navigator.credentials.get({ publicKey }).then(async (cred) => {
				let pos;
				try { pos = await locate(); } catch (e) { showResult("bad", "No location", locationMessage(e)); return; }
				const r = cred.response;
				const payload = {
					id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
					response: {
						clientDataJSON: bufToB64u(r.clientDataJSON),
						authenticatorData: bufToB64u(r.authenticatorData),
						signature: bufToB64u(r.signature),
						userHandle: r.userHandle ? bufToB64u(r.userHandle) : null,
					},
				};
				const res = await call("door_unlock", {
					credential: JSON.stringify(payload),
					latitude: pos.coords.latitude, longitude: pos.coords.longitude, accuracy: pos.coords.accuracy,
					client_time: new Date().toISOString(),
				});
				if (res.ok) showResult("ok", "Door open", res.message);
				else showResult("bad", "Door not opened", res.message);
			}).catch(() => {
				$("hint").textContent = "Cancelled. Tap Open a door to try again.";
				prefetchDoor();
			});
		});
		prefetchDoor();
	}

	function wirePunch(doors) {
		const btn = $("punch-btn");
		btn.addEventListener("click", () => {
			if (!punchOptions || Date.now() - optionsAt > 110000) { $("hint").textContent = "Getting ready. Tap again."; btn.disabled = true; prefetchOptions(); return; }
			const o = punchOptions; punchOptions = null; btn.disabled = true;
			const publicKey = Object.assign({}, o, { challenge: b64uToBuf(o.challenge), allowCredentials: [] });
			// navigator.credentials.get must run inside this click, before any await
			navigator.credentials.get({ publicKey }).then(async (cred) => {
				let pos;
				try { pos = await locate(); } catch (e) { showResult("bad", "No location", locationMessage(e)); return; }
				const r = cred.response;
				const payload = {
					id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
					response: {
						clientDataJSON: bufToB64u(r.clientDataJSON),
						authenticatorData: bufToB64u(r.authenticatorData),
						signature: bufToB64u(r.signature),
						userHandle: r.userHandle ? bufToB64u(r.userHandle) : null,
					},
				};
				const res = await call("punch_submit", {
					credential: JSON.stringify(payload),
					latitude: pos.coords.latitude, longitude: pos.coords.longitude, accuracy: pos.coords.accuracy,
					client_time: new Date().toISOString(),
				});
				if (res.ok) showResult("ok", res.employee_name ? "Welcome, " + res.employee_name : "Done", res.message);
				else if (res.status === "Pending Review") showResult("review", "Sent for review", res.message);
				else showResult("bad", "Not recorded", res.message);
			}).catch(() => {
				$("hint").textContent = "Cancelled. Tap Punch to try again.";
				prefetchOptions();
			});
		});
		$("again-btn").addEventListener("click", () => { show("punch"); prefetchOptions(); if (doors) prefetchDoor(); });
		if (doors) wireDoor();
		if (loggedIn) {
			$("session-only").hidden = false;
			$("add-phone").addEventListener("click", (e) => {
				e.preventDefault();
				$("enrol-intro").textContent = "Add this phone to your account.";
				wireEnrol("add_my_phone_start", "add_my_phone_finish", { start: {}, finish: {} });
			});
		}
		show("punch");
		prefetchOptions();
	}

	// ---- start -----------------------------------------------------------------------------
	(async function init() {
		if (!supported()) {
			showResult("bad", "Not supported", "This needs a secure (https) page and a phone browser with passkeys. Update your browser and try again.");
			return;
		}
		const st = await call("status");
		if (!st.enabled) { show("off"); return; }
		$("consent").textContent = st.consent.text;
		if (enrolToken) {
			$("enrol-intro").textContent = "Set up this phone to punch.";
			wireEnrol("enrol_start", "enrol_finish", { start: { token: enrolToken }, finish: { token: enrolToken } });
		} else {
			wirePunch(!!st.doors);
		}
	})();
})();
