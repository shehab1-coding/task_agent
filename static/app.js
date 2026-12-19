// CSRF: echo the csrf_token cookie as a header on state-changing requests.
(function () {
  const origFetch = window.fetch;
  window.fetch = function (url, opts) {
    opts = opts || {};
    const method = (opts.method || "GET").toUpperCase();
    if (method !== "GET" && method !== "HEAD") {
      const m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      if (m) opts.headers = Object.assign({}, opts.headers,
        { "X-CSRF-Token": decodeURIComponent(m[1]) });
    }
    return origFetch(url, opts);
  };
})();

// global error surface for the record page status line
window.addEventListener("error", function (e) {
    var el = document.getElementById("rec-courses-status");
    if (el) el.textContent = "خطأ في الواجهة: " + e.message;
});
window.addEventListener("unhandledrejection", function (e) {
    var el = document.getElementById("rec-courses-status");
    var msg = (e.reason && e.reason.message) ? e.reason.message : String(e.reason);
    if (el) el.textContent = "خطأ في التحميل: " + msg;
});

// ================================
// CONFIG
// ================================
const API_BASE = ""; // Relative path so it works on any domain or tunnel link
let SESSION_ID = "session_" + Date.now();
let isLoginMode = true;
let selfRegOpen = true;   // entry policy — set from the server (owner-controlled)
let UNI_NAME = "";        // v16 note 1: the logged-in student's OWN university ("" = none/guest)
let UNI_NAME_EN = "";
const ADVISOR_AVATAR_SVG = `<svg viewBox="0 0 64 64" role="img" aria-label="المرشد الأكاديمي"><circle cx="32" cy="32" r="31" fill="#dbeafe"/><path d="M14 58c2-11 9-16 18-16s16 5 18 16" fill="#1d4ed8"/><path d="M27 43h10l-5 13z" fill="#fff"/><path d="M30 45h4l-1 9h-2z" fill="#dc2626"/><circle cx="32" cy="29" r="11" fill="#f2c29b"/><path d="M21 28c0-8 5-12 11-12s11 4 11 12c-3-5-7-7-11-7s-8 2-11 7z" fill="#334155"/><path d="M32 8 8 18l24 10 24-10z" fill="#0f2f66"/><path d="M20 23v8c0 4 24 4 24 0v-8l-12 5z" fill="#16407f"/><path d="M53 19v13" stroke="#f59e0b" stroke-width="3" stroke-linecap="round"/><circle cx="53" cy="34" r="3" fill="#f59e0b"/><circle cx="27" cy="30" r="1.6" fill="#14213d"/><circle cx="37" cy="30" r="1.6" fill="#14213d"/><path d="M27 36c3 2 7 2 10 0" fill="none" stroke="#9a3412" stroke-width="2" stroke-linecap="round"/></svg>`;
function scrollToSection(id) { const el = document.getElementById(id); if (el) el.scrollIntoView({ behavior: "smooth", block: "start" }); }

// ================================
// COMPACT COURSE PICKERS (R2-2) + SECTION TABS (R2-1/5)
// Card grid instead of full-width rows: code chip + name + hours
// together, clear selected state, search on long lists, sticky
// summary (selected count/hours) with the action, bounded scrolling.
// ================================
function courseCardHTML(c, opts) {
    opts = opts || {};
    const code = c.code || c.course_code || "";
    const name = c.name || c.course_name || "";
    const hours = c.credit_hours || 0;
    const search = (code + " " + name).toLowerCase();
    let h = '<div class="course-card' + (opts.selected ? " selected" : "")
        + (opts.muted ? " muted" : "") + '" data-search="' + esc(search)
        + '" data-hours="' + hours + '" data-code="' + esc(code) + '">';
    h += '<label class="course-card-main">';
    if (opts.inputClass) {
        h += '<input type="' + (opts.inputType || "checkbox") + '" class="'
            + opts.inputClass + '" value="' + esc(code) + '"'
            + (opts.name ? ' name="' + opts.name + '"' : "")
            + (opts.selected ? " checked" : "")
            + (opts.onchange ? ' onchange="' + opts.onchange + '"' : "") + '>';
    }
    h += '<span class="course-code-chip">' + esc(code) + '</span>'
        + '<span class="course-card-name">' + esc(name) + '</span>'
        + '<span class="course-hours">' + hours + ' ساعة</span></label>';
    if (opts.extra) h += opts.extra;
    if (c.eligible === false && (c.missing_prerequisites || []).length) {
        h += '<div class="course-card-note">متطلبات سابقة ناقصة: '
            + esc(c.missing_prerequisites.join("، ")) + '</div>';
    }
    h += '</div>';
    return h;
}

function coursePickerHTML(id, cardsHTML, summaryHTML, searchable) {
    let h = '<div class="course-picker" id="' + id + '">';
    if (searchable) {
        h += '<input type="search" class="course-search" placeholder="ابحث بكود المقرر أو اسمه..." '
            + 'aria-label="بحث في المقررات" oninput="filterCourseCards(this)">';
    }
    h += '<div class="course-grid bounded-list">' + cardsHTML + '</div>';
    if (summaryHTML) h += '<div class="picker-summary">' + summaryHTML + '</div>';
    h += '</div>';
    return h;
}

function filterCourseCards(input) {
    const picker = input.closest(".course-picker");
    if (!picker) return;
    const q = normalizeOtpDigits(input.value) ? input.value.trim().toLowerCase()
        : input.value.trim().toLowerCase();
    picker.querySelectorAll(".course-card").forEach(card => {
        card.style.display = (!q || (card.dataset.search || "").includes(q))
            ? "" : "none";
    });
}

function pickerSelection(pickerId, inputClass) {
    const picker = document.getElementById(pickerId);
    if (!picker) return { count: 0, hours: 0, codes: [] };
    let count = 0, hours = 0; const codes = [];
    picker.querySelectorAll("." + inputClass + ":checked").forEach(cb => {
        count++; codes.push(cb.value);
        const card = cb.closest(".course-card");
        hours += card ? Number(card.dataset.hours || 0) : 0;
    });
    return { count, hours, codes };
}

function updatePickerSummary(pickerId, inputClass, summaryId) {
    const sel = pickerSelection(pickerId, inputClass);
    const picker = document.getElementById(pickerId);
    if (picker) {
        picker.querySelectorAll(".course-card").forEach(card => {
            const cb = card.querySelector("." + inputClass);
            card.classList.toggle("selected", !!(cb && cb.checked));
        });
    }
    setText(summaryId, "المختار: " + sel.count + " مقرر · " + sel.hours + " ساعة");
    return sel;
}

// R2-1/5: one section visible at a time inside a page.
function showPageSection(group, targetId, btn) {
    document.querySelectorAll('[data-section-panel="' + group + '"]')
        .forEach(el => { el.style.display = el.id === targetId ? "" : "none"; });
    document.querySelectorAll('[data-section-group="' + group + '"]')
        .forEach(el => el.classList.toggle("active", el === btn
            || el.dataset.sectionTarget === targetId));
}

let RECORD_SECTION = "journey";
function showRecordSection(section) {
    // Official (non-trial) accounts have no journey; fall back to grades.
    if (section === "journey" && typeof IS_TRIAL !== "undefined" && !IS_TRIAL
        && PROFILE_DATA) section = "grades";
    RECORD_SECTION = section;
    document.querySelectorAll("[data-record-panel]").forEach(el => {
        el.style.display = el.dataset.recordPanel === section ? "" : "none";
    });
    document.querySelectorAll("[data-record-tab]").forEach(el => {
        el.classList.toggle("active", el.dataset.recordTab === section);
        if (el.dataset.recordTab === "journey") {
            el.style.display = (typeof IS_TRIAL !== "undefined" && !IS_TRIAL
                && PROFILE_DATA) ? "none" : "";
        }
    });
}


// Dynamic branding (note 1): the header/footer/title show the student's
// own university once he is logged in; guests see no university name.
function applyBranding(data) {
    if (!data) return;
    UNI_NAME = data.university_name || "";
    UNI_NAME_EN = data.university_name_en || "";
    const sub = document.getElementById("uni-name-sub");
    if (sub) sub.textContent = (UNI_NAME_EN || UNI_NAME) ? ((UNI_NAME_EN || UNI_NAME) + " · AI-Powered") : "AI-Powered";
    const foot = document.getElementById("uni-footer");
    if (foot) foot.textContent = UNI_NAME ? ("© 2026 " + UNI_NAME) : "© 2026 Smart Academic Advisor";
    const title = document.getElementById("page-title");
    if (title) title.textContent = UNI_NAME_EN ? ("Smart Academic Advisor — " + UNI_NAME_EN) : "Smart Academic Advisor";
    const wl = document.getElementById("welcome-line");
    if (wl) wl.textContent = "مرحباً! أنا مستشارك الأكاديمي الذكي" + (UNI_NAME ? " في " + UNI_NAME : "") + ".";
}

function resetChatUI() {
    // Fresh empty chat (used on page load and by the New Chat button)
    SESSION_ID = "session_" + Date.now();

    // Clear UI and show fresh welcome message
    const container = document.getElementById("chat-messages");
    container.innerHTML = `
        <div class="msg-row bot-row">
            <div class="avatar bot-avatar advisor-avatar">${ADVISOR_AVATAR_SVG}</div>
            <div class="bubble bot-bubble">
              <p>مرحباً! أنا مستشارك الأكاديمي الذكي${UNI_NAME ? " في " + UNI_NAME : ""}.</p>
              <p>يمكنك سؤالي عن أي موضوع أكاديمي، أو أخبرني ببياناتك (ساعات، GPA، حضور) وهحللها فوراً!</p>
              <p class="msg-time">Now</p>
            </div>
        </div>
    `;
    
    // Refresh sidebar WITHOUT auto-loading any session
    loadChats(true);

    // Focus input
    document.getElementById("chat-input").focus();
}

function newChat() {
    if (!confirm("هل تريد بدء محادثة جديدة؟ سيتم مسح الرسائل الحالية. / Start a new chat? Current messages will be cleared.")) return;
    resetChatUI();
}

// ================================
// AUTHENTICATION LOGIC
// ================================
async function checkAuth() {
    try {
        const res = await fetch(API_BASE + "/check_auth");
        const data = await res.json();
        applyBranding(data);
        if (typeof data.self_registration_open === "boolean") selfRegOpen = data.self_registration_open;
        if (data.logged_in) {
            window.CURRENT_USERNAME = data.username;
            document.getElementById("auth-modal").classList.remove("active");
            document.getElementById("user-info-display").textContent = "مرحباً، " + data.username;
            setText("profile-entry-initial", (data.username || "؟").trim()[0] || "؟");
            loadChats(true);
            resetChatUI();
            loadRecord();
        } else {
            applyAccessPolicyUI();
            document.getElementById("auth-modal").classList.add("active");
        }
    } catch (err) {
        console.error("Auth check failed", err);
    }
}

// Entry policy: OPEN = self-registration offered; CLOSED (contracted
// university) = register form hidden, entry via the university account only.
function applyAccessPolicyUI() {
    const sw = document.getElementById("auth-switch");
    const msg = document.getElementById("auth-closed-msg");
    if (selfRegOpen) {
        if (sw) sw.style.display = "";
        if (msg) msg.style.display = "none";
    } else {
        if (!isLoginMode) toggleAuthMode();   // never sit on the register form
        if (sw) sw.style.display = "none";
        if (msg) msg.style.display = "";
    }
}

async function refreshAccessPolicy() {
    try {
        const res = await fetch(API_BASE + "/api/access-policy");
        const data = await res.json();
        if (typeof data.self_registration_open === "boolean") selfRegOpen = data.self_registration_open;
    } catch (err) { /* keep last known policy */ }
    applyAccessPolicyUI();
}

// University-account entry (v16 note 14): sends the student to HIS
// university platform's own login page (the platform is a separate system;
// the student signs in THERE and returns with a signed launch token). When
// no platform connection is configured, the server answers with the honest
// not-activated notice page — no session is ever created from here.
function universityLogin() {
    window.location.href = API_BASE + "/auth/platform/start";
}

// ================================
// PROFILE + ACCOUNT SETTINGS (R2-3/4/6/7/11/12/13/14)
// One «إعدادات الحساب» entry inside the profile; options open small
// windows; light ✕ / Esc / outside-click close back to the same page.
// ================================
let PROFILE_DATA = null;
const YEAR_LABELS = { 1: "الأولى", 2: "الثانية", 3: "الثالثة", 4: "الرابعة", 5: "الخامسة", 6: "السادسة" };
const TERM_LABELS_JS = { fall: "فصل الخريف", spring: "فصل الربيع", summer: "الفصل الصيفي" };

function setText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
}

function renderProfile(p) {
    if (!p) return;
    PROFILE_DATA = p;
    const name = p.full_name || p.username || window.CURRENT_USERNAME || "";
    const initial = (name.trim()[0] || "؟");
    setText("profile-avatar", initial);
    setText("profile-entry-initial", initial);
    setText("profile-full-name", name || "الملف الشخصي");
    setText("profile-uni-faculty",
        [p.university_name, p.faculty_name].filter(Boolean).join(" — ") || "—");
    const adv = document.getElementById("profile-advisor-line");
    if (adv) {
        // R2-13: advisor name only when one is actually assigned.
        adv.style.display = p.advisor_name ? "" : "none";
        adv.textContent = p.advisor_name ? "مرشدي الأكاديمي: " + p.advisor_name : "";
    }
    const total = p.total_hours_required || 0;
    const done = p.credit_hours_completed || 0;
    setText("profile-stat-gpa", "المعدل التراكمي: " + Number(p.gpa || 0).toFixed(2));
    setText("profile-stat-hours", "الساعات المنجزة: " + done + (total ? " من " + total : ""));
    setText("profile-stat-progress", "تقدم التخرج: " +
        (total ? Math.round(1000 * done / total) / 10 : 0) + "%");
    setText("profile-name", p.full_name || "—");
    setText("profile-username", p.username || window.CURRENT_USERNAME || "—");
    setText("profile-student-id", p.student_id || "—");
    setText("profile-university", p.university_name || "—");
    setText("profile-faculty", p.faculty_name || "—");
    setText("profile-spec", p.specialization_name || p.specialization || "—");
    setText("profile-year", YEAR_LABELS[p.current_year] || "—");
    setText("profile-term", TERM_LABELS_JS[p.current_term] || "—");
    const groupRow = document.getElementById("profile-group-row");
    if (groupRow) groupRow.style.display = p.group ? "" : "none";
    setText("profile-group", p.group || "—");
    setText("profile-semesters", String(p.semesters_completed ?? 0));
    setText("profile-email", p.email || "—");
    // R2-8/9: read-only basic strip in the record page.
    setText("rec-basic-year", "السنة الدراسية الحالية: " + (YEAR_LABELS[p.current_year] || "—"));
    setText("rec-basic-term", "الفصل الدراسي الحالي: " + (TERM_LABELS_JS[p.current_term] || "—"));
    setText("rec-basic-semesters", "عدد الفصول الدراسية المكتملة: " + (p.semesters_completed ?? 0));
}

async function loadProfile() {
    try {
        const res = await fetch(API_BASE + "/api/student/profile");
        const data = await res.json();
        if (data.success) renderProfile(data.profile);
    } catch (e) { /* profile keeps last known values */ }
}

function showSettingsView(view) {
    ["options", "basic", "email", "password", "delete"].forEach(v => {
        const el = document.getElementById("settings-view-" + v);
        if (el) el.style.display = v === view ? "" : "none";
    });
}

async function openSettings() {
    const modal = document.getElementById("settings-modal");
    if (!modal) return;
    modal.style.display = "flex";
    modal.classList.add("active");
    showSettingsView("options");
    ["set-basic-msg", "set-email-msg", "set-pass-msg", "delete-account-msg",
     "set-pass-current-err", "set-pass-new-err", "set-pass-confirm-err"]
        .forEach(id => setText(id, ""));
    ["delete-account-password", "set-pass-current", "set-pass-new",
     "set-pass-confirm", "set-email"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.value = "";
    });
    const delConfirm = document.getElementById("delete-account-confirm");
    if (delConfirm) delConfirm.checked = false;
    if (typeof EMAIL_OTP !== "undefined") EMAIL_OTP.clear();
    try {
        const res = await fetch(API_BASE + "/api/student/profile");
        const data = await res.json();
        if (data.success) {
            const p = data.profile || {};
            renderProfile(p);
            // R2-3: username displays its current value (from the
            // profile payload, not a possibly-unset global).
            document.getElementById("set-username").value =
                p.username || window.CURRENT_USERNAME || "";
            document.getElementById("set-name").value = p.full_name || "";
            document.getElementById("set-student-id").value = p.student_id || "";
            document.getElementById("set-spec").value = p.specialization || "undecided";
            document.getElementById("set-current-year").value = String(p.current_year || 0);
            document.getElementById("set-current-term").value = p.current_term || "";
            document.getElementById("set-semesters").value = p.semesters_completed ?? 0;
            document.getElementById("set-training").checked = !!p.training_done;
            setText("settings-current-email", p.email || "لا يوجد بريد مسجل");
            setText("set-email-current", p.email || "—");
        }
    } catch (e) { /* panel still opens; fields stay as-is */ }
    if (window.innerWidth <= 900) {
        const sb = document.getElementById("sidebar");
        if (sb && sb.classList.contains("open")) toggleSidebar();
    }
}

function closeSettings() {
    const modal = document.getElementById("settings-modal");
    if (modal) { modal.style.display = "none"; modal.classList.remove("active"); }
}

async function saveBasicData() {
    // R2-12: nothing applies before the explicit «حفظ» button.
    const msg = document.getElementById("set-basic-msg");
    msg.style.color = "";
    const payload = {
        username: document.getElementById("set-username").value.trim(),
        full_name: document.getElementById("set-name").value.trim(),
        student_id: document.getElementById("set-student-id").value.trim(),
        specialization: document.getElementById("set-spec").value,
        current_year: parseInt(document.getElementById("set-current-year").value || "0", 10),
        current_term: document.getElementById("set-current-term").value,
        training_done: document.getElementById("set-training").checked
    };
    if (!payload.full_name) { msg.textContent = "اكتب الاسم الكامل"; return; }
    try {
        const res = await fetch(API_BASE + "/api/student/profile", {
            method: "PUT", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload) });
        const data = await res.json();
        if (!data.success) { msg.textContent = data.error || "تعذر الحفظ"; return; }
        window.CURRENT_USERNAME = data.profile.username || payload.username;
        setText("user-info-display", "مرحباً، " + window.CURRENT_USERNAME);
        renderProfile(data.profile);
        dashLoaded = false; mapLoaded = false; planLoadedOnce = false;
        wiCourses = null; recCoursesLoaded = false; transcriptLoaded = false;
        msg.style.color = "var(--success)";
        msg.textContent = "تم حفظ البيانات بنجاح";
    } catch (e) { msg.textContent = "تعذر الاتصال بالخادم"; }
}

async function sendEmailChangeCode() {
    const msg = document.getElementById("set-email-msg");
    const email = document.getElementById("set-email").value.trim();
    if (!email) { msg.textContent = "اكتب البريد الإلكتروني الجديد أولاً"; return; }
    msg.textContent = "جاري إرسال الكود...";
    try {
        const res = await fetch(API_BASE + "/api/student/change-email/send-code", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email }) });
        const data = await res.json();
        msg.textContent = data.error || data.message || "";
        if (!data.error) {
            EMAIL_OTP.clear();
            if (data.dev_code) {
                EMAIL_OTP.set(data.dev_code);
                msg.textContent += " (الكود: " + data.dev_code + ")";
            }
            EMAIL_OTP.focus(0);
        }
    } catch (e) { msg.textContent = "تعذر الاتصال بالخادم"; }
}

async function confirmEmailChange() {
    const msg = document.getElementById("set-email-msg");
    const email = document.getElementById("set-email").value.trim();
    const code = document.getElementById("set-email-code").value.trim();
    if (!email) { msg.textContent = "اكتب البريد الإلكتروني الجديد أولاً"; return; }
    if (!code) { msg.textContent = "اكتب كود التأكيد الذي وصلك على البريد الجديد"; return; }
    try {
        const res = await fetch(API_BASE + "/api/student/change-email/confirm", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email, code }) });
        const data = await res.json();
        if (!data.success) { msg.textContent = data.error || "تعذر تغيير البريد"; return; }
        msg.style.color = "var(--success)";
        msg.textContent = data.message || "تم تغيير بريدك الإلكتروني بنجاح";
        setText("settings-current-email", data.email || email);
        setText("set-email-current", data.email || email);
        setText("profile-email", data.email || email);
        EMAIL_OTP.clear();
        loadProfile();
    } catch (e) { msg.textContent = "تعذر الاتصال بالخادم"; }
}

async function changeStudentPassword() {
    const cur = document.getElementById("set-pass-current").value;
    const nw = document.getElementById("set-pass-new").value;
    const confirm = document.getElementById("set-pass-confirm").value;
    const curErr = document.getElementById("set-pass-current-err");
    const newErr = document.getElementById("set-pass-new-err");
    const confirmErr = document.getElementById("set-pass-confirm-err");
    const msg = document.getElementById("set-pass-msg");
    curErr.textContent = ""; newErr.textContent = "";
    confirmErr.textContent = ""; msg.textContent = ""; msg.style.color = "";
    if (!cur) { curErr.textContent = "اكتب كلمة المرور الحالية"; return; }
    if (!(nw.length >= 8 && /[A-Za-z\u0600-\u06FF]/.test(nw) && /[0-9]/.test(nw))) {
        newErr.textContent = "كلمة المرور يجب أن تكون 8 أحرف على الأقل وتحتوي على حروف وأرقام";
        return;
    }
    if (confirm !== nw) {
        confirmErr.textContent = "تأكيد كلمة المرور الجديدة غير مطابق";
        return;
    }
    try {
        const res = await fetch(API_BASE + "/api/student/change-password", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ current_password: cur, new_password: nw,
                                   confirm_password: confirm })
        });
        const data = await res.json();
        if (!data.success) {
            if ((data.error || "").includes("الحالية")) curErr.textContent = data.error;
            else if ((data.error || "").includes("تأكيد")) confirmErr.textContent = data.error;
            else msg.textContent = data.error || "تعذر تغيير كلمة المرور";
            return;
        }
        msg.style.color = "var(--success)";
        msg.textContent = data.message || "تم تغيير كلمة المرور بنجاح";
        document.getElementById("set-pass-current").value = "";
        document.getElementById("set-pass-new").value = "";
        document.getElementById("set-pass-confirm").value = "";
    } catch (e) {
        msg.textContent = "خطأ في الاتصال بالخادم";
    }
}


async function deleteStudentAccount() {
    const password = document.getElementById("delete-account-password").value;
    const confirmed = document.getElementById("delete-account-confirm").checked;
    const msg = document.getElementById("delete-account-msg");
    msg.textContent = "";
    if (!password) { msg.textContent = "اكتب كلمة المرور الحالية للتأكيد"; return; }
    if (!confirmed) { msg.textContent = "فعّل مربع تأكيد حذف الحساب نهائياً أولاً"; return; }
    if (!confirm("سيُحذف حسابك وبياناتك نهائياً ولا يمكن التراجع. هل أنت متأكد؟")) return;
    try {
        const res = await fetch(API_BASE + "/api/student/delete-account", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ password })
        });
        const data = await res.json();
        if (!data.success) { msg.textContent = data.error || "تعذر حذف الحساب"; return; }
        closeSettings();
        document.getElementById("chat-messages").innerHTML = "";
        document.getElementById("user-info-display").textContent = "";
        document.getElementById("history-section").style.display = "none";
        document.getElementById("history-list").innerHTML = "";
        if (!isLoginMode) toggleAuthMode();
        document.getElementById("auth-modal").classList.add("active");
        const authError = document.getElementById("auth-error");
        if (authError) authError.textContent = data.message || "تم حذف حسابك نهائياً";
    } catch (e) {
        msg.textContent = "خطأ في الاتصال بالخادم — لم يُحذف الحساب";
    }
}

// v19 (comment 1): registration choices come ONLY from the system's own
// lists — universities present in the system, and under each, only its
// faculties with a published regulation whose registration is open.
let REG_OPTIONS = [];
async function loadRegistrationOptions() {
    try {
        const res = await fetch(API_BASE + "/api/registration-options");
        const data = await res.json();
        REG_OPTIONS = data.universities || [];
    } catch (e) { REG_OPTIONS = []; }
    const uniSel = document.getElementById("reg-university");
    if (!uniSel) return;
    uniSel.innerHTML = "";
    REG_OPTIONS.forEach(u => {
        const o = document.createElement("option");
        o.value = u.slug; o.textContent = u.name_ar;
        uniSel.appendChild(o);
    });
    fillFacultyOptions();
}
function fillFacultyOptions() {
    const uniSel = document.getElementById("reg-university");
    const facSel = document.getElementById("reg-faculty");
    if (!uniSel || !facSel) return;
    const u = REG_OPTIONS.find(x => x.slug === uniSel.value);
    facSel.innerHTML = "";
    (u ? u.faculties : []).forEach(f => {
        const o = document.createElement("option");
        o.value = f.slug; o.textContent = f.name_ar;
        facSel.appendChild(o);
    });
}
document.addEventListener("change", e => {
    if (e.target && e.target.id === "reg-university") fillFacultyOptions();
});


// Six-digit confirmation-code boxes (registration + email change,
// R2-4): each group syncs into its hidden input so callers read one
// joined value. Typing advances, Backspace goes back, paste spreads.
function otpBoxes() {
    return Array.from(document.querySelectorAll(".otp-box:not(.email-otp-box):not(.forgot-otp-box)"));
}
function emailOtpBoxes() {
    return Array.from(document.querySelectorAll(".email-otp-box"));
}
function forgotOtpBoxes() {
    return Array.from(document.querySelectorAll(".forgot-otp-box"));
}
function normalizeOtpDigits(value) {
    return String(value || "")
        .replace(/[٠-٩]/g, d => String("٠١٢٣٤٥٦٧٨٩".indexOf(d)))
        .replace(/[۰-۹]/g, d => String("۰۱۲۳۴۵۶۷۸۹".indexOf(d)))
        .replace(/\D/g, "");
}
function makeOtpGroup(boxesFn, hiddenId) {
    const group = {
        boxes: boxesFn,
        sync() {
            const boxes = boxesFn();
            boxes.forEach(box => box.classList.toggle("filled", !!box.value));
            const hidden = document.getElementById(hiddenId);
            if (hidden) hidden.value = boxes.map(box => box.value).join("");
        },
        fill(start, digits) {
            const boxes = boxesFn();
            const clean = normalizeOtpDigits(digits);
            for (let i = 0; i < clean.length && start + i < boxes.length; i++) {
                boxes[start + i].value = clean[i];
            }
            group.sync();
            return boxes;
        },
        set(code) {
            const boxes = boxesFn();
            boxes.forEach(box => { box.value = ""; });
            group.fill(0, normalizeOtpDigits(code).slice(0, boxes.length));
        },
        clear() {
            boxesFn().forEach(box => { box.value = ""; });
            group.sync();
        },
        focus(index) {
            const boxes = boxesFn();
            const box = boxes[Math.max(0, Math.min(index, boxes.length - 1))];
            if (box) { box.focus(); if (box.select) box.select(); }
        },
        init() {
            boxesFn().forEach((box, index) => {
                if (box.dataset.otpReady) return;
                box.dataset.otpReady = "1";
                box.addEventListener("focus", () => { if (box.select) box.select(); });
                box.addEventListener("input", () => {
                    const digits = normalizeOtpDigits(box.value);
                    if (!digits) { box.value = ""; group.sync(); return; }
                    if (digits.length >= 6) {
                        group.set(digits.slice(0, 6));
                        group.focus(5);
                    } else if (digits.length > 1) {
                        group.fill(index, digits);
                        group.focus(index + digits.length);
                    } else {
                        box.value = digits;
                        group.sync();
                        if (index < 5) group.focus(index + 1);
                    }
                });
                box.addEventListener("keydown", e => {
                    const boxes = boxesFn();
                    if (e.key === "Backspace") {
                        if (box.value) {
                            e.preventDefault(); box.value = ""; group.sync();
                        } else if (index > 0) {
                            e.preventDefault();
                            boxes[index - 1].value = ""; group.sync();
                            group.focus(index - 1);
                        }
                    } else if (e.key === "Delete") {
                        e.preventDefault(); box.value = ""; group.sync();
                    } else if (e.key === "ArrowRight") {
                        e.preventDefault(); group.focus(index + 1);
                    } else if (e.key === "ArrowLeft") {
                        e.preventDefault(); group.focus(index - 1);
                    } else if (e.key === "Home") {
                        e.preventDefault(); group.focus(0);
                    } else if (e.key === "End") {
                        e.preventDefault(); group.focus(boxes.length - 1);
                    }
                });
                box.addEventListener("paste", e => {
                    e.preventDefault();
                    const text = (e.clipboardData || window.clipboardData)
                        .getData("text");
                    const digits = normalizeOtpDigits(text);
                    if (!digits) return;
                    if (digits.length >= 6) {
                        group.set(digits.slice(0, 6));
                        group.focus(5);
                    } else {
                        group.fill(index, digits);
                        group.focus(index + digits.length);
                    }
                });
            });
            group.sync();
        }
    };
    return group;
}
const REG_OTP = makeOtpGroup(otpBoxes, "reg-code");
const EMAIL_OTP = makeOtpGroup(emailOtpBoxes, "set-email-code");
const FORGOT_OTP = makeOtpGroup(forgotOtpBoxes, "forgot-code");
function syncOtpCode() { REG_OTP.sync(); }
function fillOtpBoxes(start, digits) { return REG_OTP.fill(start, digits); }
function setOtpCode(code) { REG_OTP.set(code); }
function clearOtpCode() { REG_OTP.clear(); }
function focusOtpBox(index) { REG_OTP.focus(index); }
function initOtpBoxes() { REG_OTP.init(); EMAIL_OTP.init(); FORGOT_OTP.init(); }
if (typeof document !== "undefined" && document.querySelectorAll) {
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initOtpBoxes);
    } else {
        initOtpBoxes();
    }
}

function toggleAuthMode() {
    if (!selfRegOpen && isLoginMode) {
        // closed mode: there is no register form to switch to
        document.getElementById("auth-error").textContent = "التسجيل المفتوح مقفول — ادخل بحساب الجامعة";
        return;
    }
    isLoginMode = !isLoginMode;
    document.getElementById("auth-error").textContent = "";
    document.getElementById("auth-username").value = "";
    document.getElementById("auth-password").value = "";
    clearOtpCode();
    const regFields = document.getElementById("register-fields");

    const usernameLabel = document.getElementById("auth-username-label");
    const usernameInput = document.getElementById("auth-username");
    if (isLoginMode) {
        // Login accepts username OR email; registration has its own
        // separate email field, so there the field is username only.
        if (usernameLabel) usernameLabel.textContent = "اسم المستخدم أو البريد الإلكتروني";
        if (usernameInput) usernameInput.placeholder = "Username or email";
        document.getElementById("auth-title").textContent = "تسجيل الدخول";
        document.getElementById("auth-btn-text").textContent = "دخول";
        document.getElementById("auth-switch-text").textContent = "ليس لديك حساب؟";
        document.getElementById("auth-switch-link").textContent = "سجل الآن";
        if (regFields) regFields.style.display = "none";
        const fl = document.getElementById("forgot-link-row");
        if (fl) fl.style.display = "";
    } else {
        if (usernameLabel) usernameLabel.textContent = "اسم المستخدم";
        if (usernameInput) usernameInput.placeholder = "اسم المستخدم";
        document.getElementById("auth-title").textContent = "إنشاء حساب";
        document.getElementById("auth-btn-text").textContent = "تسجيل";
        document.getElementById("auth-switch-text").textContent = "لديك حساب بالفعل؟";
        document.getElementById("auth-switch-link").textContent = "سجل الدخول";
        if (regFields) { regFields.style.display = ""; loadRegistrationOptions(); }
        const fl = document.getElementById("forgot-link-row");
        if (fl) fl.style.display = "none";
        const ff = document.getElementById("forgot-fields");
        if (ff) ff.style.display = "none";
    }
}


function toggleForgotPassword() {
    const panel = document.getElementById("forgot-fields");
    if (!panel) return;
    const show = panel.style.display === "none";
    panel.style.display = show ? "" : "none";
    document.getElementById("auth-error").textContent = "";
    if (show) {
        const email = document.getElementById("forgot-email");
        const ident = document.getElementById("auth-username").value.trim();
        if (email && !email.value && ident.includes("@")) email.value = ident;
        if (email) email.focus();
    }
}

async function sendForgotCode() {
    const email = document.getElementById("forgot-email").value.trim();
    const msg = document.getElementById("forgot-msg");
    if (!email) { msg.textContent = "اكتب بريدك الإلكتروني أولاً"; return; }
    msg.textContent = "جاري إرسال الكود...";
    try {
        const res = await fetch(API_BASE + "/api/password-reset/send-code", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email })
        });
        const data = await res.json();
        msg.textContent = data.error || data.message || "";
        if (!data.error) {
            FORGOT_OTP.clear();
            if (data.dev_code) {
                FORGOT_OTP.set(data.dev_code);
                msg.textContent += " (الكود: " + data.dev_code + ")";
            }
            FORGOT_OTP.focus(0);
        }
    } catch (err) { msg.textContent = "خطأ في الاتصال بالخادم"; }
}

async function submitForgotPassword() {
    const email = document.getElementById("forgot-email").value.trim();
    const code = document.getElementById("forgot-code").value.trim();
    const newPw = document.getElementById("forgot-new-password").value;
    const confirm = document.getElementById("forgot-confirm-password").value;
    const msg = document.getElementById("forgot-msg");
    const errorEl = document.getElementById("auth-error");
    if (!email) { msg.textContent = "اكتب بريدك الإلكتروني أولاً"; return; }
    if (!code) { msg.textContent = "اكتب كود الاستعادة الذي وصلك على البريد الإلكتروني"; return; }
    if (newPw !== confirm) { msg.textContent = "تأكيد كلمة المرور الجديدة غير مطابق"; return; }
    msg.textContent = "جاري التحميل...";
    try {
        const res = await fetch(API_BASE + "/api/password-reset/confirm", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email, code, new_password: newPw,
                                   confirm_password: confirm })
        });
        const data = await res.json();
        if (data.error) { msg.textContent = data.error; return; }
        FORGOT_OTP.clear();
        document.getElementById("forgot-new-password").value = "";
        document.getElementById("forgot-confirm-password").value = "";
        toggleForgotPassword();
        errorEl.style.color = "#15803d";
        errorEl.textContent = data.message || "تم تعيين كلمة المرور الجديدة — سجّل الدخول الآن.";
    } catch (err) { msg.textContent = "خطأ في الاتصال بالخادم"; }
}

async function sendRegCode() {
    const email = document.getElementById("reg-email").value.trim();
    const msg = document.getElementById("reg-code-msg");
    if (!email) { msg.textContent = "اكتب بريدك الإلكتروني أولاً"; return; }
    msg.textContent = "جاري إرسال الكود...";
    try {
        const res = await fetch(API_BASE + "/api/register/send-code", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email })
        });
        const data = await res.json();
        msg.textContent = data.error || data.message || "";
        if (!data.error) {
            clearOtpCode();
            if (data.dev_code) {
                setOtpCode(data.dev_code);
                msg.textContent += " (الكود: " + data.dev_code + ")";
            }
            focusOtpBox(0);
        }
    } catch (err) { msg.textContent = "خطأ في الاتصال بالخادم"; }
}

async function submitAuth() {
    const username = document.getElementById("auth-username").value.trim();
    const password = document.getElementById("auth-password").value.trim();
    const errorEl = document.getElementById("auth-error");
    
    if (!username || !password) {
        errorEl.textContent = "الرجاء إدخال اسم المستخدم وكلمة المرور";
        return;
    }

    if (!isLoginMode && !selfRegOpen) {
        errorEl.textContent = "التسجيل المفتوح مقفول — ادخل بحساب الجامعة";
        return;
    }

    errorEl.textContent = "جاري التحميل...";

    const endpoint = isLoginMode ? "/login" : "/register";
    let payload = { username, password };
    if (!isLoginMode) {
        payload = {
            username, password,
            name: document.getElementById("reg-name").value.trim(),
            email: document.getElementById("reg-email").value.trim(),
            university: document.getElementById("reg-university").value,
            faculty: document.getElementById("reg-faculty").value,
            current_year: document.getElementById("reg-year").value || null,
            code: document.getElementById("reg-code").value.trim()
        };
        if (!payload.code) {
            errorEl.textContent = "اكتب كود التأكيد الذي وصلك على البريد الإلكتروني";
            return;
        }
        if (!payload.name || !payload.email || !payload.university || !payload.faculty) {
            errorEl.textContent = "أكمل الاسم والبريد والجامعة والكلية من القوائم";
            return;
        }
    }
    try {
        const res = await fetch(API_BASE + endpoint, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const data = await res.json();

        if (data.error) {
            errorEl.textContent = data.error;
        } else if (!isLoginMode) {
            // v19: a fresh account must verify its email before the first
            // login — registration no longer signs the student in.
            errorEl.style.color = "#15803d";
            errorEl.textContent = data.message || "تم إنشاء حسابك — سجّل الدخول الآن";
            const devBox = document.getElementById("reg-dev-link");
            if (devBox && data.dev_verification_link) {
                const a = document.createElement("a");
                a.href = data.dev_verification_link;
                a.textContent = "رابط تأكيد البريد (وضع التطوير — للتجربة المحلية فقط)";
                a.target = "_blank";
                devBox.innerHTML = "";
                devBox.appendChild(a);
            }
            toggleAuthMode();
        } else {
            errorEl.textContent = "";
            document.getElementById("auth-modal").classList.remove("active");
            document.getElementById("user-info-display").textContent = "مرحباً، " + data.username;
            setText("profile-entry-initial", (data.username || "؟").trim()[0] || "؟");
            loadChats(true);
            resetChatUI();
            loadRecord();
        }
    } catch (err) {
        errorEl.textContent = "خطأ في الاتصال بالخادم";
    }
}

let allSessions = [];

async function logout() {
    try {
        await fetch(API_BASE + "/logout", { method: "POST" });
        document.getElementById("chat-messages").innerHTML = "";
        document.getElementById("user-info-display").textContent = "";
        document.getElementById("history-section").style.display = "none";
        document.getElementById("history-list").innerHTML = "";
        if (!isLoginMode) toggleAuthMode();
        refreshAccessPolicy();
        document.getElementById("auth-modal").classList.add("active");
    } catch (err) {
        console.error("Logout failed", err);
    }
}

async function loadChats(skipAutoLoad = false) {
    try {
        const res = await fetch(API_BASE + "/get_chats");
        const data = await res.json();
        if (data.success && data.sessions && data.sessions.length > 0) {
            allSessions = data.sessions;
            
            const historySection = document.getElementById("history-section");
            const historyList = document.getElementById("history-list");
            if(historySection) historySection.style.display = "block";
            if(historyList) historyList.innerHTML = "";
            
            data.sessions.forEach(session => {
                const btn = document.createElement("button");
                btn.className = "sidebar-item history-item";
                btn.textContent = session.title;
                btn.onclick = () => loadSession(session.session_id);
                if(historyList) historyList.appendChild(btn);
            });
            
            // Auto-load the most recent session only if not skipped
            if (!skipAutoLoad) {
                loadSession(data.sessions[0].session_id);
            }
        } else {
            const historySection = document.getElementById("history-section");
            if(historySection) historySection.style.display = "none";
        }
    } catch (err) {
        console.error("Failed to load chats", err);
    }
}

function loadSession(sessionId) {
    const session = allSessions.find(s => s.session_id === sessionId);
    if (!session) return;
    
    SESSION_ID = sessionId;
    
    const container = document.getElementById("chat-messages");
    container.innerHTML = `
        <div class="msg-row bot-row">
            <div class="avatar bot-avatar advisor-avatar">${ADVISOR_AVATAR_SVG}</div>
            <div class="bubble bot-bubble">
              <p>مرحباً بعودتك! أنا مستشارك الأكاديمي الذكي.</p>
              <p class="msg-time">Now</p>
            </div>
        </div>
    `;
    
    session.messages.forEach(msg => {
        appendMessage(msg.text, msg.sender);
    });
    
    switchTab('chat');
}

// ================================
// NAVIGATION & SIDEBAR
// ================================
function switchTab(tab) {
    // Hide all contents
    document.querySelectorAll(".tab-content").forEach(el => el.classList.remove("active"));
    
    // Deactivate all nav items (sidebar items)
    document.querySelectorAll(".sidebar-item").forEach(el => el.classList.remove("active"));
    
    // Show target content
    const targetContent = document.getElementById("tab-" + tab);
    if (targetContent) targetContent.classList.add("active");
    
    // Activate target nav item
    const targetBtn = document.getElementById("tab-" + tab + "-btn");
    if (targetBtn) targetBtn.classList.add("active");

    if (tab === "record") loadRecord();
    if (tab === "dashboard") loadDashboard();
    if (tab === "whatif") wiInit();
    if (tab === "plan") loadPlan(false);
    if (tab === "prereqmap") loadPrereqMap();
    if (tab === "mydata") loadMyData();
    if (tab === "profile") loadProfile();

    // Close sidebar on mobile after clicking
    if (window.innerWidth <= 768) {
        document.getElementById("sidebar").classList.remove("open");
        const overlay = document.getElementById("sidebar-overlay");
        if (overlay) overlay.classList.remove("active");
    }
}

function toggleSidebar() {
    const sidebar = document.getElementById("sidebar");
    sidebar.classList.toggle("open");
    const overlay = document.getElementById("sidebar-overlay");
    if (overlay) overlay.classList.toggle("active");
}

// ================================
// HEALTH CHECK
// ================================
async function checkHealth() {
    try {
        const res = await fetch(API_BASE + "/health");
        if (res.ok) {
            const dot = document.querySelector(".status-dot");
            dot.classList.add("online");
            document.getElementById("status-text").textContent = "AI Online";
        }
    } catch {
        document.getElementById("status-text").textContent = "Offline — start app.py";
    }
}

// ================================
// CHAT LOGIC
// ================================
function getTime() {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function appendMessage(text, sender, routeLabel) {
    const container = document.getElementById("chat-messages");

    const row = document.createElement("div");
    row.className = "msg-row " + (sender === "user" ? "user-row" : "bot-row");

    const avatar = document.createElement("div");
    avatar.className = "avatar " + (sender === "user" ? "user-avatar" : "bot-avatar advisor-avatar");
    if (sender === "user") avatar.textContent = "ط"; else avatar.innerHTML = ADVISOR_AVATAR_SVG;

    const bubble = document.createElement("div");
    bubble.className = "bubble " + (sender === "user" ? "user-bubble" : "bot-bubble");

    // Format markdown-like text
    bubble.innerHTML = formatText(text) + `<p class="msg-time">${getTime()}</p>`;
    if (routeLabel) {   // sent by the server only when SHOW_ROUTE is on
        const tag = document.createElement("span");
        tag.className = "route-tag";
        tag.textContent = routeLabel;
        bubble.appendChild(tag);
    }

    row.appendChild(avatar);
    row.appendChild(bubble);
    container.appendChild(row);
    container.scrollTop = container.scrollHeight;
}

function formatText(text) {
    // XSS guard (post-judging review 2026-12-10): escape ALL HTML first,
    // then apply the markdown-like transforms on the escaped text. Chat
    // text (the student's own, the bot's, or a stored message) must never
    // become live markup in the page.
    return esc(text)
        // Bidi safety (live bug 2026-12-12): wrap every Latin run
        // (English course name/code) in <bdi> so it cannot scramble the
        // Arabic around it. Runs before the markdown transforms, while
        // the text still holds no HTML tags of ours.
        .replace(/[A-Za-z][A-Za-z0-9 '&().,\/-]*[A-Za-z0-9)]|[A-Za-z]/g,
                 "<bdi>$&</bdi>")
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/\*(.+?)\*/g, "<em>$1</em>")
        .replace(/```[\s\S]*?```/g, "")
        .replace(/#{1,3}\s(.+)/g, "<strong>$1</strong>")
        .replace(/\n/g, "<br>")
        .replace(/^- (.+)/gm, "• $1");
}

function showTyping() {
    const container = document.getElementById("chat-messages");
    const row = document.createElement("div");
    row.className = "msg-row bot-row";
    row.id = "typing-row";

    const avatar = document.createElement("div");
    avatar.className = "avatar bot-avatar advisor-avatar";
    avatar.innerHTML = ADVISOR_AVATAR_SVG;

    const indicator = document.createElement("div");
    indicator.className = "typing-indicator";
    indicator.innerHTML = "<span></span><span></span><span></span>";

    row.appendChild(avatar);
    row.appendChild(indicator);
    container.appendChild(row);
    container.scrollTop = container.scrollHeight;
}

function removeTyping() {
    const el = document.getElementById("typing-row");
    if (el) el.remove();
}

async function sendMessage() {
    const input = document.getElementById("chat-input");
    const btn = document.getElementById("send-btn");
    const text = input.value.trim();

    if (!text) return;

    appendMessage(text, "user");
    input.value = "";
    input.style.height = "auto";
    btn.disabled = true;
    showTyping();

    try {
        // إرسال الطلب إلى مسار الـ chat في الباك إند
        const res = await fetch(API_BASE + "/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ message: text, session_id: SESSION_ID, lang: (window.ADVISOR_PREFS || {}).lang || "ar" })
        });

        if (res.status === 401) {
            removeTyping();
            document.getElementById("auth-modal").classList.add("active");
            return;
        }

        // استقبال الرد اللي راجع من _handle_chat
        const data = await res.json();
        removeTyping();

        if (data.error) {
            // في حالة وجود خطأ (مثل 429 أو 500)
            appendMessage("خطأ: " + data.error, "bot");
        } else {
            // عرض الـ reply اللي راجع من الباك إند
            appendMessage(data.reply, "bot", data.route_label);
            
            // تحديث القائمة الجانبية إذا كانت هذه الجلسة جديدة
            if (!allSessions.some(s => s.session_id === SESSION_ID)) {
                loadChats(true);
            }
        }
    } catch (err) {
        removeTyping();
        appendMessage("تعذر الاتصال بالخادم. تأكد من تشغيل التطبيق على المنفذ 5000.", "bot");
    }

    btn.disabled = false;
    input.focus();
}
function handleKey(e) {
    // Auto-resize textarea
    const ta = document.getElementById("chat-input");
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 120) + "px";

    // Send on Enter (not Shift+Enter)
    if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
    }
}

// ================================
// INIT
// ================================
document.addEventListener("DOMContentLoaded", () => {
    checkHealth();
    checkAuth();
    // Re-check every 10 seconds
    setInterval(checkHealth, 10000);
});

// ================================
// MY RECORD TAB
// ================================
let recCoursesLoaded = false;

let REC_COURSES = [];
function renderRecCoursePicker() {
    const box = document.getElementById("rec-course-picker");
    if (!box) return;
    if (!REC_COURSES.length) {
        box.innerHTML = '<p style="color:var(--text-muted)">تعذر تحميل المقررات — سجل الدخول من جديد</p>';
        return;
    }
    const current = document.getElementById("rec-course").value;
    box.innerHTML = coursePickerHTML("rec-picker",
        REC_COURSES.map(c => courseCardHTML(c, {
            inputClass: "rec-course-radio", inputType: "radio",
            name: "rec-course-choice", selected: c.code === current,
            onchange: "recCoursePicked(this)"
        })).join(""),
        '<span id="rec-picker-summary">اختر مقرراً واحداً</span>', true);
}
function recCoursePicked(radio) {
    document.getElementById("rec-course").value = radio.value;
    const sel = updatePickerSummary("rec-picker", "rec-course-radio",
                                    "rec-picker-summary");
    setText("rec-picker-summary", "المختار: " + radio.value + " · "
            + sel.hours + " ساعة");
}

async function loadRecord() {
    loadStudentExtras();
    try {
        const statusEl = document.getElementById("rec-courses-status");
        if (!recCoursesLoaded) {
            if (statusEl) statusEl.textContent = "جاري تحميل المقررات...";
            const res = await fetch(API_BASE + "/api/courses");
            if (!res.ok) throw new Error("courses HTTP " + res.status);
            const data = await res.json();
            if (!data.success || !data.courses || data.courses.length === 0) {
                REC_COURSES = [];
                renderRecCoursePicker();
                if (statusEl) statusEl.textContent = "أعاد الخادم " + (data.courses ? data.courses.length : 0) + " مقرر";
            }
            if (data.success && data.courses && data.courses.length > 0) {
                REC_COURSES = data.courses;
                renderRecCoursePicker();
                recCoursesLoaded = true;
                if (statusEl) statusEl.textContent = "تم تحميل " + data.courses.length + " مقرر";
            }
        }
        const res = await fetch(API_BASE + "/api/student/grades");
        const data = await res.json();
        if (!data.success) return;
        fillProfile(data.profile);
        applyRecordMode(data.official);
        setupJourneyVisibility(data.profile);
        renderGrades(data.grades);
    } catch (err) {
        console.error("loadRecord failed", err);
        if (!recCoursesLoaded) renderRecCoursePicker();
        const statusEl = document.getElementById("rec-courses-status");
        if (statusEl) statusEl.textContent = "خطأ: " + err.message;
    }
}



function fillProfile(p) {
    // R2-6/8: بياناتي lives in the profile page; the record shows the
    // basic strip read-only (renderProfile fills both).
    renderProfile(p);
}


async function addGrade() {
    const msg = document.getElementById("rec-grade-msg");
    msg.style.color = "";
    const course_code = document.getElementById("rec-course").value;
    const grade = document.getElementById("rec-grade").value;
    const term = document.getElementById("rec-term").value;
    if (!course_code) { msg.textContent = "اختر المقرر أولاً"; return; }
    msg.textContent = "جاري الحفظ...";
    try {
        const res = await fetch(API_BASE + "/api/student/grades", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ course_code, grade, term })
        });
        const data = await res.json();
        if (data.error) {
            msg.style.color = "";
            msg.textContent = data.error;
        } else {
            msg.style.color = "var(--success)";
            msg.textContent = "تم حفظ الدرجة بنجاح";
            document.getElementById("rec-term").value = "";
            loadRecord();
        }
    } catch (err) {
        msg.textContent = "خطأ في الاتصال بالخادم";
    }
}

async function deleteGrade(id) {
    try {
        const res = await fetch(API_BASE + "/api/student/grades/" + id, { method: "DELETE" });
        const data = await res.json();
        if (data.error) alert(data.error);
        loadRecord();
    } catch (err) {
        console.error("deleteGrade failed", err);
    }
}

// Review note 6: official (contracted) mode -> the record is read-only data
// received from the university platform; trial mode -> manual entry, clearly
// labeled as trial data entered by the student himself.
let recordOfficial = false;

function applyRecordMode(official) {
    recordOfficial = !!official;
    const manual = document.getElementById("record-manual");
    if (manual) manual.style.display = recordOfficial ? "none" : "";
    const banner = document.getElementById("record-mode-banner");
    if (banner) {
        banner.style.display = "block";
        if (recordOfficial) {
            banner.style.background = "#eaf1fe";
            banner.style.border = "1px solid #c7d9fb";
            banner.style.color = "#1e40af";
            banner.textContent = "سجل أكاديمي رسمي: هذه البيانات مُستلمة من منصة الجامعة ولا يمكن تعديلها يدوياً. عند وجود خطأ في بياناتك تواصل مع إدارة الكلية أو مرشدك الأكاديمي.";
        } else {
            banner.style.background = "#fef9e3";
            banner.style.border = "1px solid #e7d27a";
            banner.style.color = "#7a5b00";
            banner.textContent = "وضع تجريبي: هذا السجل مُدخل منك يدوياً لأغراض التجربة فقط، وليس سجلاً رسمياً صادراً عن الجامعة.";
        }
    }
}

function renderGrades(grades) {
    const box = document.getElementById("rec-grades-list");
    if (!grades || grades.length === 0) {
        box.innerHTML = '<p style="color:var(--text-muted); font-size:0.85rem; text-align:center; padding:20px 0;">' +
            (recordOfficial ? "لا توجد درجات مسجلة بعد في سجلك الرسمي" : "لا توجد درجات بعد — أضف أول مقرر من الأعلى") + "</p>";
        return;
    }
    const statusNames = { passed: "ناجح", failed: "راسب", in_progress: "قيد الدراسة", withdrawn: "منسحب" };
    let html = '<table class="grades-table"><thead><tr><th>المقرر</th><th>التقدير</th><th>الفصل</th><th>الحالة</th><th></th></tr></thead><tbody>';
    grades.forEach(g => {
        html += '<tr>' +
            '<td>' + g.course_code + ' — ' + (g.course_name || "") + '</td>' +
            '<td><strong>' + g.grade + '</strong></td>' +
            '<td>' + (g.term || "—") + '</td>' +
            '<td>' + (statusNames[g.status] || g.status) + '</td>' +
            '<td>' + (recordOfficial ? "" : '<button class="grade-del" onclick="deleteGrade(' + g.id + ')" title="حذف">حذف</button>') + '</td>' +
            '</tr>';
    });
    html += '</tbody></table>';
    box.innerHTML = html;
}

// alive marker: proves THIS app.js actually loaded and ran
try {
    var _st = document.getElementById("rec-courses-status");
    if (_st && _st.textContent.indexOf("جاري") !== 0 && _st.textContent.indexOf("تم تحميل") !== 0) {
        _st.textContent = "اضغط هنا لتحميل المقررات";
    }
} catch (e) {}

// ================================
// DASHBOARD TAB
// ================================
let dashLoaded = false;

function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, c =>
        ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function loadDashboard() {
    if (dashLoaded) return;
    try {
        const res = await fetch(API_BASE + "/api/student/dashboard");
        const data = await res.json();
        if (!data.success) throw new Error(data.error || "HTTP " + res.status);
        dashLoaded = true;
        document.getElementById("dash-loading").style.display = "none";
        document.getElementById("dash-content").style.display = "block";

        const p = data.progress;
        document.getElementById("dash-percent").textContent = data.percent_complete + "%";
        document.getElementById("dash-bar").style.width = Math.min(data.percent_complete, 100) + "%";
        document.getElementById("dash-hours").textContent = "الساعات: " + p.credit_hours_completed + "/" + p.total_hours_required + " (المتبقي " + p.credit_hours_remaining + ")";
        document.getElementById("dash-gpa").textContent = "GPA: " + Number(p.gpa || 0).toFixed(2);
        const levelNames = { freshman: "الأول", sophomore: "الثاني", junior: "الثالث", senior: "الرابع" };
        document.getElementById("dash-level").textContent = "المستوى: " + (levelNames[p.level] || p.level || "—");
        document.getElementById("dash-spec-stat").textContent = "التخصص: " + (p.specialization_name || "—");

        const sevStyle = { high: "background:rgba(220,38,38,.08);border:1px solid rgba(220,38,38,.35);color:#b91c1c",
                           medium: "background:rgba(217,119,6,.1);border:1px solid rgba(217,119,6,.4);color:#92400e",
                           info: "background:rgba(37,99,235,.08);border:1px solid rgba(37,99,235,.35);color:#1d4ed8" };
        const sevIcon = { high: "تنبيه مرتفع:", medium: "تنبيه:", info: "ملاحظة:" };
        document.getElementById("dash-warnings").innerHTML = (data.warnings && data.warnings.length)
            ? '<div class="card" style="padding:16px 18px"><h3 style="margin-bottom:10px">تنبيهات مبكرة</h3>' +
              data.warnings.map(w => '<div style="border-radius:10px;padding:10px 14px;margin-bottom:8px;' + (sevStyle[w.severity] || sevStyle.info) + '">' + (sevIcon[w.severity] || "ملاحظة:") + " " + esc(w.text) + "</div>").join("") + "</div>"
            : '<div class="card" style="padding:14px 18px;color:var(--success)">لا توجد تنبيهات أكاديمية — الوضع الأكاديمي مستقر</div>';
        loadSpecialization();
        refreshReviewStatus();

        const reqNames = { credit_hours: "الساعات", gpa: "GPA", attendance: "الحضور", duration: "المدة", training: "التدريب", graduation_project: "مشروع التخرج" };
        document.getElementById("dash-checks").innerHTML = data.eligibility.checks.map(c =>
            '<div class="stat-item">' + (c.ok ? "مكتمل: " : "غير مكتمل: ") + (reqNames[c.requirement] || c.requirement) + ": " + esc(c.detail) + "</div>"
        ).join("");

        document.getElementById("dash-categories").innerHTML = data.categories.map(cat => {
            const pct = cat.total_hours ? Math.round(100 * cat.passed_hours / cat.total_hours) : 0;
            const chips = cat.missing.map(m =>
                '<span class="map-chip ' + (m.available ? "chip-avail" : "chip-blocked") + '" title="' +
                (m.available ? "متاح تسجله" : "ناقصه: " + esc(m.missing_prerequisites.join(", "))) + '">' +
                esc(m.code) + " (" + m.credit_hours + "h)" + (m.is_elective ? " (اختياري)" : "") + "</span>"
            ).join(" ");
            return '<div class="card dash-cat"><h3>' + esc(cat.category) + '</h3>' +
                '<div class="dash-cat-stats">' + cat.passed_hours + "/" + cat.total_hours + " ساعة · " + cat.passed_courses + "/" + cat.total_courses + " مقرر</div>" +
                '<div class="progress-bar-wrap"><div class="progress-bar" style="width:' + pct + '%"></div></div>' +
                (chips ? '<div class="dash-missing">' + chips + "</div>" : '<div class="dash-missing" style="color:var(--success)">مكتملة</div>') +
                "</div>";
        }).join("");
    } catch (err) {
        document.getElementById("dash-loading").innerHTML = '<div class="placeholder-icon">•</div><p>تعذر التحميل: ' + esc(err.message) + ' — <a href="#" onclick="dashLoaded=false;loadDashboard();return false;">حاول تاني</a></p>';
    }
}

// ================================
// WHAT-IF TAB
// ================================
let wiCourses = null;


async function wiInit() {
    const rows = document.getElementById("wi-rows");
    const msg = document.getElementById("wi-msg");
    if (msg) msg.textContent = "";
    try {
        const res = await fetch(API_BASE + "/api/student/whatif");
        const data = await res.json();
        if (!data.success) throw new Error(data.error || "HTTP " + res.status);
        wiCourses = data.courses || [];
        const termLine = document.getElementById("wi-term-line");
        if (termLine) termLine.textContent = data.current_term_label
            ? "الفصل الحالي: " + data.current_term_label
            : "مقررات الفصل الحالي المسجلة";
        const grades = ["A+","A","A-","B+","B","B-","C+","C","C-","D+","D","D-","F","P"];
        if (!wiCourses.length) {
            rows.innerHTML = '<p style="color:var(--text-muted); padding:14px 0">لا توجد مقررات مسجلة في الفصل الحالي بعد. سجّل مقررات الفصل الحالي من «سجلي الأكاديمي» أولاً، وستظهر هنا تلقائياً.</p>';
            document.getElementById("wi-run-btn").disabled = true;
            return;
        }
        document.getElementById("wi-run-btn").disabled = false;
        rows.innerHTML = '<div class="course-grid">' + wiCourses.map(c =>
            courseCardHTML(c, { extra:
                '<div class="course-card-controls"><label>التقدير المتوقع</label>'
                + '<select class="wi-grade compact-select" data-course="' + esc(c.course_code)
                + '" aria-label="التقدير المتوقع لمقرر ' + esc(c.course_code) + '">'
                + grades.map(g => '<option>' + g + '</option>').join("")
                + '</select></div>' })).join("") + '</div>';
    } catch (err) {
        if (msg) msg.textContent = "تعذر تحميل مقررات الفصل الحالي: " + err.message;
    }
}



async function wiRun() {
    const msg = document.getElementById("wi-msg");
    msg.textContent = "";
    const planned = [];
    document.querySelectorAll("#wi-rows .wi-grade").forEach(sel => {
        if (sel.dataset.course) planned.push({ course_code: sel.dataset.course, grade: sel.value });
    });
    if (!planned.length) { msg.textContent = "لا توجد مقررات مسجلة في الفصل الحالي للمحاكاة"; return; }
    const btn = document.getElementById("wi-run-btn");
    btn.disabled = true;
    try {
        const res = await fetch(API_BASE + "/api/student/whatif", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ planned_grades: planned })
        });
        const data = await res.json();
        if (!data.success) { msg.textContent = "تنبيه: " + (data.error || "خطأ"); return; }
        document.getElementById("wi-placeholder").style.display = "none";
        document.getElementById("wi-current").textContent = "الحالي: GPA " + data.current.gpa.toFixed(2) + " · " + data.current.hours + "h";
        document.getElementById("wi-projected").textContent = "المتوقع: GPA " + data.projected.gpa.toFixed(2);
        const d = data.delta_gpa;
        document.getElementById("wi-delta").textContent = "الفرق: " + (d >= 0 ? "+" : "") + d.toFixed(2);
        document.getElementById("wi-hours").textContent = "الساعات: " + data.projected.hours + " (المتبقي " + data.projected.hours_remaining + ")";
        const levelNames = { freshman: "الأول", sophomore: "الثاني", junior: "الثالث", senior: "الرابع" };
        document.getElementById("wi-level").textContent = "المستوى: " + (levelNames[data.projected.level] || data.projected.level);
        document.getElementById("wi-note").textContent = data.projected.gpa >= 2.0
            ? "المعدل التراكمي المتوقع فوق حد التخرج (2.0)"
            : "المعدل التراكمي المتوقع تحت حد التخرج (2.0) — يلزم تحقيق تقديرات أعلى";
        document.querySelector("#tab-whatif .result-content").style.display = "block";
    } catch (err) {
        msg.textContent = "خطأ في الاتصال بالخادم";
    }
    btn.disabled = false;
}

// ================================
// PLAN TAB
// ================================
let planData = null;
let planLoadedOnce = false;


async function loadPlan(force) {
    if (planLoadedOnce && !force) return;
    planLoadedOnce = true;
    const msg = document.getElementById("plan-msg");
    msg.textContent = "";
    const wantSummer = !!(document.getElementById("plan-want-summer") || {}).checked;
    const btn = document.getElementById("plan-gen-btn");
    btn.disabled = true;
    try {
        const res = await fetch(API_BASE + "/api/student/plan" + (wantSummer ? "?summer=1" : ""));
        const data = await res.json();
        if (!data.success) throw new Error(data.error || "HTTP " + res.status);
        const nt = data.next_term || {};
        document.getElementById("plan-current-term").textContent = "الفصل الحالي: " + (nt.current_term_label || "غير محدد");
        document.getElementById("plan-next-term").textContent = "الفصل القادم: " + (nt.next_term_label || "يُحدد بعد اختيار الفصل الحالي");
        const summerWrap = document.getElementById("plan-summer-wrap");
        if (summerWrap) summerWrap.style.display = nt.summer_option ? "" : "none";
        const needs = document.getElementById("plan-needs-term");
        if (data.needs_current_term || !data.plan) {
            planData = null; planState = null;
            if (needs) needs.style.display = "";
            document.getElementById("plan-placeholder").style.display = "";
            document.getElementById("plan-result").style.display = "none";
            msg.textContent = data.message || "حدد الفصل الدراسي الحالي أولاً من سجلك الأكاديمي.";
            return;
        }
        if (needs) needs.style.display = "none";
        planData = data;
        document.getElementById("plan-placeholder").style.display = "none";
        document.getElementById("plan-result").style.display = "block";
        const pl = data.plan;
        planState = {
            planned: (pl.courses || []).slice(),
            alternatives: (pl.alternatives || []).slice(),
            locked: (pl.locked || []).slice(),
            maxHours: pl.max_hours_allowed,
            maxCourses: pl.max_courses_allowed,
            semester: pl.semester_type,
            semesterLabel: pl.next_term_label || nt.next_term_label || "",
            currentTermLabel: pl.current_term_label || nt.current_term_label || "",
            wantSummer: wantSummer,
            gpa: pl.gpa,
            onProbation: pl.on_probation,
            swapFor: null
        };
        renderPlanEditor();
    } catch (err) {
        msg.textContent = "تعذر التحميل: " + err.message;
    }
    btn.disabled = false;
}

// ─── Next-term plan editor (v16 note 7) ─────────────────────────────────────
let planState = null;

function planTotalHours() {
    return planState.planned.reduce((s, c) => s + (c.credit_hours || 0), 0);
}

function renderPlanEditor() {
    if (!planState) return;
    const semNames = { fall: "فصل الخريف", spring: "فصل الربيع", summer: "الفصل الصيفي" };
    const total = planTotalHours();
    document.getElementById("plan-summary").innerHTML =
        '<div class="stat-item">الفصل الحالي: ' + esc(planState.currentTermLabel || "—") + "</div>" +
        '<div class="stat-item">الفصل القادم: ' + esc(planState.semesterLabel || semNames[planState.semester] || planState.semester) + "</div>" +
        '<div class="stat-item" id="plan-total-hours">إجمالي ساعات الخطة: ' + total + "/" + planState.maxHours + "</div>" +
        '<div class="stat-item">عدد المقررات: ' + planState.planned.length + "/" + planState.maxCourses + "</div>" +
        '<div class="stat-item">GPA: ' + Number(planState.gpa).toFixed(2) + (planState.onProbation ? " (تحت الإنذار الأكاديمي)" : "") + "</div>";
    const wrap = document.getElementById("plan-table-wrap");
    if (!planState.planned.length) {
        wrap.innerHTML = '<p style="color:var(--text-muted); text-align:center; padding:20px 0;">الخطة فارغة حالياً — أضف مقررات من قائمة البدائل المتاحة بالأسفل.</p>';
    } else {
        let html = '<table class="grades-table" id="plan-table"><thead><tr><th>المقرر</th><th>الاسم</th><th>ساعات</th><th>مستوى</th><th>ملاحظة</th><th>إجراء</th></tr></thead><tbody>';
        planState.planned.forEach((c, i) => {
            const note = c.retake ? "إعادة" : (c.elective ? "اختياري" : "");
            let action = '<button class="chip" onclick="planRemove(' + i + ')">حذف</button> '
                       + '<button class="chip" onclick="planStartSwap(' + i + ')">استبدال</button>';
            if (planState.swapFor === i) {
                const opts = planState.alternatives.map((a, j) =>
                    '<option value="' + j + '">' + esc(a.code) + " (" + a.credit_hours + "h)</option>").join("");
                action = '<select id="swap-select">' + opts + '</select> '
                       + '<button class="chip" onclick="planConfirmSwap(' + i + ')">تأكيد الاستبدال</button> '
                       + '<button class="chip" onclick="planCancelSwap()">إلغاء</button>';
            }
            html += "<tr><td><strong>" + esc(c.code) + "</strong></td><td>" + esc(c.name) + "</td><td>" + c.credit_hours + "</td><td>" + c.level + "/" + c.semester + "</td><td>" + note + "</td><td>" + action + "</td></tr>";
        });
        html += "</tbody></table>";
        wrap.innerHTML = html;
    }
    const altBox = document.getElementById("plan-alternatives");
    if (altBox) {
        let ah = "";
        if (planState.alternatives.length) {
            ah += '<h3 style="margin:20px 0 6px">مقررات بديلة متاحة</h3>'
                + '<p style="color:var(--text-muted); font-size:0.88rem; margin-bottom:10px">مقررات مفتوحة لك (متطلباتها مستوفاة ولم تجتزها بعد). يمكنك إضافتها إلى الخطة أو استبدال مقرر مخطط بها، بما لا يتجاوز الحد الأقصى المسموح به من الساعات وعدد المقررات.</p>'
                + coursePickerHTML("plan-alt-picker",
                    planState.alternatives.map((c, j) =>
                        courseCardHTML(c, { extra:
                            '<div class="course-card-controls">'
                            + (c.retake ? '<span class="course-hours">إعادة</span>' : (c.elective ? '<span class="course-hours">اختياري</span>' : ''))
                            + '<span class="course-hours">مستوى ' + c.level + '/' + c.semester + '</span>'
                            + '<button class="chip" onclick="planAdd(' + j + ')">إضافة إلى الخطة</button></div>' })
                    ).join(""),
                    '<span>ساعات الخطة الحالية: ' + total + '/' + planState.maxHours
                    + ' · المقررات: ' + planState.planned.length + '/' + planState.maxCourses + '</span>',
                    true);
        }
        if (planState.locked.length) {
            ah += '<h3 style="margin:20px 0 6px">مقررات مقفلة بمتطلبات سابقة</h3>'
                + '<p style="color:var(--text-muted); font-size:0.88rem; margin-bottom:10px">لا يمكن تسجيل هذه المقررات في الفصل القادم قبل اجتياز متطلباتها السابقة الموضحة أمام كل مقرر.</p>'
                + coursePickerHTML("plan-locked-picker",
                    planState.locked.map(c =>
                        courseCardHTML(c, { muted: true, extra:
                            '<div class="course-card-note">المتطلبات الناقصة: '
                            + (c.missing_prerequisites || []).map(esc).join("، ")
                            + '</div>' })
                    ).join(""), "", true);
        }
        altBox.innerHTML = ah;
        altBox.style.display = ah ? "block" : "none";
    }
}

async function planApplyChange(mutator, failMsg) {
    // Apply tentatively, verify against the cap locally AND on the server;
    // on any block, revert and explain clearly (note 7).
    const backup = JSON.stringify({ p: planState.planned, a: planState.alternatives });
    mutator();
    const total = planTotalHours();
    const msg = document.getElementById("plan-msg");
    if (total > planState.maxHours || planState.planned.length > planState.maxCourses) {
        const b = JSON.parse(backup);
        planState.planned = b.p; planState.alternatives = b.a;
        msg.style.color = "#b91c1c";
        msg.textContent = "لا يمكن تنفيذ هذا التعديل: إجمالي الساعات (" + total + ") سيتجاوز الحد الأقصى المسموح به لك (" + planState.maxHours + " ساعة، وبحد أقصى " + planState.maxCourses + " مقررات). احذف مقرراً أولاً أو اختر بديلاً بعدد ساعات أقل.";
        renderPlanEditor();
        return;
    }
    try {
        const res = await fetch(API_BASE + "/api/student/plan/validate", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ want_summer: !!planState.wantSummer,
                                   course_codes: planState.planned.map(c => c.code) })
        });
        const data = await res.json();
        if (!data.ok) {
            const b = JSON.parse(backup);
            planState.planned = b.p; planState.alternatives = b.a;
            msg.style.color = "#b91c1c";
            msg.textContent = "لا يمكن تنفيذ هذا التعديل: " + (data.blockers || []).join("؛ ");
            renderPlanEditor();
            return;
        }
    } catch (e) { /* server unreachable: the local cap check already ran */ }
    planState.swapFor = null;
    msg.style.color = "#15803d";
    msg.textContent = "تم تحديث الخطة. إجمالي الساعات الآن: " + planTotalHours() + "/" + planState.maxHours + ".";
    if (planData && planData.plan) {
        planData.plan.courses = planState.planned.slice();
        planData.plan.alternatives = planState.alternatives.slice();
        planData.plan.planned_hours = planTotalHours();
    }
    renderPlanEditor();
}

function planRemove(i) {
    planApplyChange(() => {
        const [c] = planState.planned.splice(i, 1);
        planState.alternatives.push(c);
    });
}

function planAdd(j) {
    planApplyChange(() => {
        const [c] = planState.alternatives.splice(j, 1);
        planState.planned.push(c);
    });
}

function planStartSwap(i) { planState.swapFor = i; renderPlanEditor(); }
function planCancelSwap() { planState.swapFor = null; renderPlanEditor(); }

function planConfirmSwap(i) {
    const sel = document.getElementById("swap-select");
    if (!sel) return;
    const j = parseInt(sel.value, 10);
    planApplyChange(() => {
        const old = planState.planned[i];
        const neu = planState.alternatives[j];
        planState.planned[i] = neu;
        planState.alternatives[j] = old;
    });
}



function openStudentReport() {
    window.open("/student/report", "_blank");
}


// ================================
// PREREQ MAP TAB
// ================================
let mapLoaded = false;

let mapData = null;
let mapView = null;   // "list" | "svg" — list is the phone-friendly default

async function loadPrereqMap() {
    if (mapLoaded) return;
    try {
        const res = await fetch(API_BASE + "/api/student/prereq-map");
        const data = await res.json();
        if (!data.success) throw new Error(data.error || "HTTP " + res.status);
        mapLoaded = true;
        mapData = data;
        document.getElementById("map-loading").style.display = "none";
        const note = document.getElementById("map-spec-note");
        if (note) note.textContent = data.specialization && data.specialization !== "undecided"
            ? "تُعرض مقررات تخصصك (" + data.specialization + ") والمقررات المشتركة بين التخصصات فقط."
            : "لم تختر تخصصك بعد — تُعرض المقررات المشتركة بين كل التخصصات فقط. بعد اختيار التخصص ستقتصر الخريطة على مقرراته.";
        renderPrereqMap(data);
        renderMapList(data);
        setMapView(window.innerWidth < 760 ? "list" : "svg");
    } catch (err) {
        document.getElementById("map-loading").innerHTML = '<div class="placeholder-icon">•</div><p>تعذر التحميل: ' + esc(err.message) + ' — <a href="#" onclick="mapLoaded=false;loadPrereqMap();return false;">حاول تاني</a></p>';
    }
}

function setMapView(view) {
    mapView = view;
    const list = document.getElementById("map-list");
    const scroll = document.getElementById("map-scroll");
    if (list) list.style.display = view === "list" ? "block" : "none";
    if (scroll) scroll.style.display = view === "svg" ? "block" : "none";
}

function renderMapList(data) {
    const wrap = document.getElementById("map-list");
    if (!wrap) return;
    const statusTxt = { passed: "ناجح", failed: "راسب", in_progress: "جاري",
                        available: "متاح للتسجيل", blocked: "محظور — متطلب ناقص" };
    const byLevel = {};
    data.nodes.forEach(n => { (byLevel[n.level] = byLevel[n.level] || []).push(n); });
    let html = "";
    Object.keys(byLevel).sort().forEach(lvl => {
        html += '<h4 style="margin:14px 0 8px">المستوى ' + lvl + '</h4>';
        byLevel[lvl].forEach(n => {
            html += '<div style="border:1px solid #dbe3ec; border-radius:10px; padding:10px 12px; margin-bottom:8px">'
                + '<strong>' + esc(n.code) + '</strong> — ' + esc(n.name)
                + ' <span style="color:var(--text-muted)">(' + n.credit_hours + ' ساعات)</span><br>'
                + '<span>' + (statusTxt[n.status] || n.status) + '</span>'
                + (n.grade ? ' — التقدير: ' + esc(n.grade) : '')
                + (n.missing_prerequisites && n.missing_prerequisites.length
                    ? '<br><span style="color:#b91c1c">المتطلبات الناقصة: ' + n.missing_prerequisites.map(esc).join("، ") + '</span>' : '')
                + (n.unlocks && n.unlocks.length
                    ? '<br><span style="color:var(--text-muted)">يفتح: ' + n.unlocks.map(esc).join("، ") + '</span>' : '')
                + '</div>';
        });
    });
    wrap.innerHTML = html || '<p style="color:var(--text-muted)">لا توجد مقررات لعرضها.</p>';
}


function renderPrereqMap(data) {
    const svg = document.getElementById("map-svg");
    const NS = "http://www.w3.org/2000/svg";
    const COL_W = 252, ROW_H = 94, NODE_W = 220, NODE_H = 76, TOP = 42, PAD = 14;
    const cols = {};
    data.nodes.forEach(n => { (cols[n.level] = cols[n.level] || []).push(n); });
    Object.values(cols).forEach(list => list.sort((a, b) => a.semester - b.semester || a.code.localeCompare(b.code)));
    const pos = {};
    Object.keys(cols).sort().forEach((lvl, ci) => {
        cols[lvl].forEach((n, ri) => { pos[n.code] = { x: PAD + ci * COL_W, y: TOP + ri * ROW_H, node: n }; });
    });
    const maxRows = Math.max(1, ...Object.values(cols).map(l => l.length));
    const W = PAD * 2 + Math.max(1, Object.keys(cols).length) * COL_W;
    const H = TOP + maxRows * ROW_H + PAD;
    svg.setAttribute("width", W);
    svg.setAttribute("height", H);
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.innerHTML = "";
    const statusFill = { passed: "#16a34a", failed: "#dc2626", in_progress: "#d97706", available: "#2563eb", blocked: "#94a3b8" };
    const statusStroke = { passed: "#15803d", failed: "#b91c1c", in_progress: "#b45309", available: "#1d4ed8", blocked: "#64748b" };
    Object.keys(cols).sort().forEach((lvl, ci) => {
        const t = document.createElementNS(NS, "text");
        t.setAttribute("x", PAD + ci * COL_W + NODE_W / 2);
        t.setAttribute("y", 25);
        t.setAttribute("text-anchor", "middle");
        t.setAttribute("class", "map-col-title");
        t.textContent = "المستوى " + lvl;
        svg.appendChild(t);
    });
    data.edges.forEach(([from, to]) => {
        if (!pos[from] || !pos[to]) return;
        const a = pos[from], b = pos[to];
        const line = document.createElementNS(NS, "path");
        const x1 = a.x + NODE_W, y1 = a.y + NODE_H / 2;
        const x2 = b.x, y2 = b.y + NODE_H / 2;
        const mid = (x1 + x2) / 2;
        line.setAttribute("d", "M" + x1 + "," + y1 + " C" + mid + "," + y1 + " " + mid + "," + y2 + " " + x2 + "," + y2);
        line.setAttribute("class", "map-edge " + (b.node.status === "blocked" ? "edge-blocked" : ""));
        svg.appendChild(line);
    });
    Object.values(pos).forEach(({ x, y, node }) => {
        const g = document.createElementNS(NS, "g");
        g.setAttribute("class", "map-node");
        g.addEventListener("click", () => showMapDetail(node));
        const title = document.createElementNS(NS, "title");
        title.textContent = node.code + " — " + node.name + " (" + node.credit_hours + " ساعة)";
        g.appendChild(title);
        const r = document.createElementNS(NS, "rect");
        r.setAttribute("x", x); r.setAttribute("y", y);
        r.setAttribute("width", NODE_W); r.setAttribute("height", NODE_H);
        r.setAttribute("rx", 10);
        r.setAttribute("fill", statusFill[node.status] || statusFill.blocked);
        r.setAttribute("stroke", statusStroke[node.status] || statusStroke.blocked);
        g.appendChild(r);
        const fo = document.createElementNS(NS, "foreignObject");
        fo.setAttribute("x", x + 9); fo.setAttribute("y", y + 7);
        fo.setAttribute("width", NODE_W - 18); fo.setAttribute("height", NODE_H - 14);
        const div = document.createElement("div");
        div.setAttribute("xmlns", "http://www.w3.org/1999/xhtml");
        div.style.cssText = "color:#fff;font-family:'IBM Plex Sans Arabic',sans-serif;line-height:1.35;overflow:hidden;height:100%;";
        div.innerHTML = '<div style="font-size:13px;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">' +
            esc(node.code) + (node.grade ? " · " + esc(node.grade) : "") + " · " + node.credit_hours + ' ساعة</div>' +
            '<div style="font-size:12px;opacity:.94;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere">' +
            esc(node.name) + '</div>';
        fo.appendChild(div);
        g.appendChild(fo);
        svg.appendChild(g);
    });
}

function showMapDetail(n) {
    const el = document.getElementById("map-detail");
    el.style.display = "block";
    const statusNames = { passed: "ناجح", failed: "راسب", in_progress: "قيد الدراسة", available: "متاح للتسجيل", blocked: "غير متاح" };
    let html = "<strong>" + esc(n.code) + " — " + esc(n.name) + "</strong> (" + n.credit_hours + " ساعة · مستوى " + n.level + " · فصل " + n.semester + (n.is_elective ? " · اختياري" : "") + ")<br>";
    html += "الحالة: " + (statusNames[n.status] || n.status) + (n.grade ? " · التقدير: <strong>" + esc(n.grade) + "</strong>" : "") + "<br>";
    if (n.prerequisites.length) {
        html += "المتطلبات السابقة: " + n.prerequisites.map(p =>
            n.missing_prerequisites.includes(p) ? '<span style="color:#dc2626">غير مستوفٍ: ' + esc(p) + "</span>" : '<span style="color:#16a34a">مستوفٍ: ' + esc(p) + "</span>"
        ).join(" · ") + "<br>";
    } else {
        html += "لا توجد متطلبات سابقة<br>";
    }
    html += n.unlocks.length ? "بيفتح: " + n.unlocks.map(esc).join(" · ") : "ليس متطلباً لأي مقرر آخر";
    el.innerHTML = html;
}

// ================================
// GRADUATION PLAN (FULL)
let gradPlanData = null;
let gradPlanView = "list";
// ================================

async function loadGradPlan() {
    const msg = document.getElementById("grad-plan-msg");
    const wrap = document.getElementById("grad-plan-wrap");
    const map = document.getElementById("grad-plan-map");
    const summary = document.getElementById("grad-plan-summary");
    msg.textContent = "";
    wrap.innerHTML = '<p style="color:var(--text-muted)">جاري حساب الخطة...</p>';
    if (map) map.innerHTML = "";
    const summer = document.getElementById("grad-summer").checked ? "1" : "0";
    try {
        const res = await fetch(API_BASE + "/api/student/graduation-plan?summer=" + summer);
        const data = await res.json();
        if (!data.success) throw new Error(data.error || ("HTTP " + res.status));
        gradPlanData = data.plan;
        renderGradPlan();
    } catch (err) {
        wrap.innerHTML = "";
        msg.textContent = "تعذر حساب الخطة: " + err.message;
    }
}

function setGradPlanView(view) {
    gradPlanView = view === "map" ? "map" : "list";
    const listBtn = document.getElementById("grad-view-list-btn");
    const mapBtn = document.getElementById("grad-view-map-btn");
    if (listBtn) { listBtn.style.background = gradPlanView === "list" ? "" : "#eef2f7"; listBtn.style.color = gradPlanView === "list" ? "" : "var(--text)"; }
    if (mapBtn) { mapBtn.style.background = gradPlanView === "map" ? "" : "#eef2f7"; mapBtn.style.color = gradPlanView === "map" ? "" : "var(--text)"; }
    if (gradPlanData) renderGradPlan();
}

function renderGradPlan() {
    const pl = gradPlanData;
    if (!pl) return;
    const wrap = document.getElementById("grad-plan-wrap");
    const map = document.getElementById("grad-plan-map");
    const summary = document.getElementById("grad-plan-summary");
    summary.innerHTML =
        '<div class="stat-item">المنجز: ' + pl.hours_completed_so_far + "/" + pl.total_hours_required + ' ساعة</div>' +
        '<div class="stat-item">المتبقي: ' + pl.hours_remaining + ' ساعة في ' + pl.semesters_count + ' فصل' + (pl.summers_count ? ' + ' + pl.summers_count + ' صيفي' : '') + '</div>' +
        '<div class="stat-item">GPA: ' + Number(pl.gpa || 0).toFixed(2) + ' — سقف الفصل الدراسي: ' + pl.cap_hours_regular + ' ساعة' + (pl.on_probation ? ' (تحت الإنذار الأكاديمي)' : '') + '</div>' +
        '<div class="stat-item">' + (pl.reaches_graduation ? 'الخطة تصل بك إلى التخرج' : 'الخطة لا تكمل إجمالي ساعات التخرج ضمن الحد الأقصى للمدة') + '</div>';
    const termNames = { fall: "فصل الخريف", spring: "فصل الربيع", summer: "الفصل الصيفي" };
    let milestones = "";
    (pl.milestones || []).forEach(m => {
        milestones += '<div style="background:rgba(37,99,235,.08);border:1px solid rgba(37,99,235,.35);border-radius:10px;padding:10px 14px;margin-bottom:10px">' + esc(m.text) + (m.after_semester ? ' (بعد الفصل الدراسي ' + m.after_semester + ')' : '') + '</div>';
    });
    let listHtml = milestones;
    (pl.semesters || []).forEach(s => {
        listHtml += '<div class="card" style="padding:14px 16px;margin-bottom:12px"><h4 style="margin-bottom:8px">الفصل ' + s.index + ' — ' + termNames[s.term_type] + ' · ' + s.planned_hours + '/' + s.cap_hours + ' ساعة · التراكمي بعد الفصل: ' + s.cumulative_hours + ' ساعة</h4>';
        listHtml += '<div class="dash-missing">' + s.courses.map(c =>
            '<span class="map-chip ' + (c.retake ? 'chip-blocked' : 'chip-avail') + '" title="' + esc(c.name) + '">' + esc(c.code) + ' (' + c.credit_hours + 'h)' + (c.retake ? ' — إعادة' : '') + '</span>').join(' ') + '</div>';
        listHtml += '<div style="font-size:.85rem;color:var(--text-muted);margin-top:8px">' + s.courses.map(c => esc(c.code) + ': ' + esc(c.name)).join(' · ') + '</div></div>';
    });
    (pl.assumptions || []).forEach(a => { listHtml += '<p style="font-size:.85rem;color:var(--text-muted)">' + esc(a) + '</p>'; });
    wrap.innerHTML = listHtml || '<p style="color:var(--text-muted)">لا توجد خطة — ربما أكملت جميع الساعات</p>';
    if (map) {
        let mapHtml = milestones + '<div class="grad-map">';
        (pl.semesters || []).forEach((s, idx) => {
            if (idx) mapHtml += '<div class="grad-map-arrow" aria-hidden="true">←</div>';
            mapHtml += '<section class="grad-map-term"><h4>الفصل ' + s.index + '<br>' + termNames[s.term_type] + '<br><span style="color:var(--text-muted);font-size:.85rem">' + s.planned_hours + '/' + s.cap_hours + ' ساعة · التراكمي ' + s.cumulative_hours + '</span></h4>' +
                s.courses.map(c => '<div class="grad-map-course"><strong>' + esc(c.code) + '</strong> (' + c.credit_hours + ' ساعة)' + (c.retake ? ' — إعادة' : '') + '<br><span style="color:var(--text-muted)">' + esc(c.name) + '</span></div>').join("") +
                '</section>';
        });
        mapHtml += '</div>';
        (pl.assumptions || []).forEach(a => { mapHtml += '<p style="font-size:.85rem;color:var(--text-muted)">' + esc(a) + '</p>'; });
        map.innerHTML = (pl.semesters || []).length ? mapHtml : '<p style="color:var(--text-muted)">لا توجد خطة — ربما أكملت جميع الساعات</p>';
        map.style.display = gradPlanView === "map" ? "" : "none";
    }
    wrap.style.display = gradPlanView === "list" ? "" : "none";
}

// ================================
// CSV TRANSCRIPT IMPORT
// ================================
async function importCSV() {
    const msg = document.getElementById("csv-msg");
    const file = document.getElementById("csv-file").files[0];
    msg.textContent = "";
    if (!file) { msg.textContent = "اختر ملف CSV الأول"; return; }
    const fd = new FormData();
    fd.append("file", file);
    try {
        const res = await fetch(API_BASE + "/api/student/import-csv", { method: "POST", body: fd });
        const data = await res.json();
        if (!data.success) throw new Error(data.error || ("HTTP " + res.status));
        msg.style.color = "var(--success)";
        msg.textContent = "تم استيراد " + data.imported + " درجة — GPA الآن " + Number(data.profile.gpa || 0).toFixed(2) + " والساعات " + data.profile.credit_hours_completed;
        if (data.errors && data.errors.length) msg.textContent += " · أخطاء: " + data.errors.join(" | ");
        dashLoaded = false;
        if (typeof loadRecord === "function") loadRecord();
    } catch (err) {
        msg.style.color = "";
        msg.textContent = "فشل الاستيراد: " + err.message;
    }
}

// ================================
// SPECIALIZATION RECOMMENDATION
// ================================
async function loadSpecialization() {
    const box = document.getElementById("dash-spec");
    if (!box) return;
    try {
        const res = await fetch(API_BASE + "/api/student/specialization");
        const data = await res.json();
        if (!data.success) throw new Error(data.error || ("HTTP " + res.status));
        const confTxt = { high: "ثقة عالية", medium: "ثقة متوسطة", low: "بيانات قليلة", none: "لا توجد بيانات" };
        let html = '<div class="card" style="padding:16px 18px"><h3 style="margin-bottom:6px">ترشيح التخصص — استناداً إلى درجاتك الفعلية</h3>';
        html += '<p style="color:var(--text-muted); font-size:0.85rem; margin-bottom:12px">الترتيب محسوب من متوسطك المرجح في مواد كل تخصص والمواد الأساسية اللي بتفتحها — مش تخمين.</p>';
        if (data.eligible === false) {
            // v16 note 6: the card is COMPLETELY hidden until the student
            // is eligible (finished level 2) — no locked/teaser notice.
            box.innerHTML = "";
            box.style.display = "none";
            return;
        }
        box.style.display = "";
        if (!data.enough_data && data.note) {
            html += '<div style="border-radius:10px;padding:10px 14px;margin-bottom:12px;background:rgba(217,119,6,.1);border:1px solid rgba(217,119,6,.4);color:#92400e">تنبيه: ' + esc(data.note) + "</div>";
        }
        html += data.ranking.map((r, i) => {
            const pct = r.score != null ? Math.round(100 * r.score / 4) : 0;
            const badges =
                (data.recommendation === r.specialization ? ' <span style="background:rgba(22,163,74,.12);color:#15803d;border-radius:12px;padding:2px 9px;font-size:.75rem">الترشيح الأول</span>' : "") +
                (r.is_current ? ' <span style="background:rgba(37,99,235,.12);color:#1d4ed8;border-radius:12px;padding:2px 9px;font-size:.75rem">تخصصك الحالي</span>' : "");
            return '<div style="border:1px solid rgba(15,23,42,.1);border-radius:12px;background:#ffffff;padding:12px 14px;margin-bottom:10px">' +
                '<div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px"><b>' + (i + 1) + ". " + esc(r.name_ar) + " (" + esc(r.name) + ")</b>" +
                "<span>" + (r.score != null ? "<b>" + Number(r.score).toFixed(2) + "</b>/4.0" : "—") + ' · <small style="color:var(--text-muted)">' + (confTxt[r.confidence] || "") + "</small></span></div>" +
                badges +
                '<div class="progress-bar-wrap" style="margin:8px 0"><div class="progress-bar" style="width:' + pct + '%"></div></div>' +
                '<div style="font-size:.88rem;line-height:1.7">' + esc(r.reason) + "</div>" +
                "</div>";
        }).join("");
        html += "</div>";
        box.innerHTML = html;
    } catch (err) {
        box.innerHTML = '<div class="card" style="padding:14px 18px;color:var(--text-muted)">تعذر تحميل ترشيح التخصص: ' + esc(err.message) + "</div>";
    }
}

// ================================
// HUMAN ADVISOR REVIEW REQUEST
// ================================
async function refreshReviewStatus() {
    const msg = document.getElementById("review-msg");
    if (!msg) return;
    try {
        const pres = await fetch(API_BASE + "/api/student/profile");
        const pdata = await pres.json();
        const line = document.getElementById("my-advisor-line");
        if (line && pdata.success && pdata.profile && pdata.profile.advisor_name) {
            line.style.display = "";
            line.textContent = "مرشدي الأكاديمي: " + pdata.profile.advisor_name;
        }
    } catch (e) { /* advisor line only */ }
    try {
        const res = await fetch(API_BASE + "/api/student/review-request");
        const data = await res.json();
        if (data.success && data.request) {
            if (data.request.status === "pending") {
                msg.style.color = "#b45309";
                msg.textContent = "لديك طلب مراجعة مفتوح منذ " + String(data.request.created_at || "").slice(0, 16) + " — ما زال قيد المراجعة";
            } else {
                msg.style.color = "var(--success)";
                msg.textContent = "تمت مراجعة آخر طلب لك وإغلاقه (" + String(data.request.resolved_at || "").slice(0, 16) + ")";
            }
        }
    } catch (e) { /* status display only */ }
}

async function submitReviewRequest() {
    const msg = document.getElementById("review-msg");
    const note = (document.getElementById("review-note").value || "").trim();
    msg.style.color = "";
    msg.textContent = "جاري إرسال الطلب...";
    try {
        const res = await fetch(API_BASE + "/api/student/review-request", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ note: note })
        });
        const data = await res.json();
        if (!data.success) throw new Error(data.error || ("HTTP " + res.status));
        msg.style.color = data.duplicate ? "#b45309" : "var(--success)";
        msg.textContent = (data.message || "تم تسجيل الطلب");
        if (!data.duplicate) document.getElementById("review-note").value = "";
    } catch (err) {
        msg.style.color = "";
        msg.textContent = "فشل إرسال الطلب: " + err.message;
    }
}

// ================================
// v15 STUDENT EXTRAS (notes 32, 34, 36, 37, 38)
// ================================
async function loadStudentExtras() {
    try {
        const q = await (await fetch(API_BASE + "/api/student/quiz-grades")).json();
        const ql = document.getElementById("quiz-grades-list");
        if (ql) {
            if (!q.quiz_grades || !q.quiz_grades.length) {
                ql.innerHTML = '<p style="color:var(--text-muted)">لا توجد درجات كويزات مسجلة بعد.</p>';
            } else {
                ql.innerHTML = q.quiz_grades.map(g =>
                    '<div style="border-bottom:1px solid rgba(15,23,42,0.07); padding:8px 0">'
                    + '<strong>' + esc(g.course_code) + '</strong> — ' + esc(g.quiz_title)
                    + ': <strong>' + g.score + ' / ' + g.max_score + '</strong></div>').join("");
            }
        }
    } catch (e) { /* extras are additive; never break the record tab */ }
    try {
        const a = await (await fetch(API_BASE + "/api/student/attendance")).json();
        const al = document.getElementById("attendance-list");
        if (al) {
            if (!a.attendance || !a.attendance.length) {
                al.innerHTML = '<p style="color:var(--text-muted)">لا توجد بيانات حضور مسجلة بعد.</p>';
            } else {
                const srcTxt = { platform: "منصة الجامعة", trial: "إدخال تجريبي غير موثّق" };
                al.innerHTML = a.attendance.map(r =>
                    '<div style="border-bottom:1px solid rgba(15,23,42,0.07); padding:8px 0">'
                    + '<strong>' + esc(r.course_code) + '</strong> (' + esc(r.session_type_label || "محاضرات") + '): حضرت ' + r.sessions_attended
                    + ' من ' + r.sessions_held + ' جلسة (' + r.rate + '%) — غياب ' + r.absences
                    + ' مرة، ويتبقى لك ' + r.remaining_absences + ' غياب قبل حد الـ 75%'
                    + ' <span style="color:var(--text-muted)">(المصدر: ' + (srcTxt[r.source] || r.source) + ')</span>'
                    + (r.at_risk ? '<br><span style="color:#b91c1c; font-weight:700">تنبيه: نسبتك أقل من 75% — راجع مرشدك فوراً.</span>' : '')
                    + (r.warning_text ? '<br><span style="color:#b45309; font-weight:700">' + esc(r.warning_text) + '</span>' : '')
                    + '</div>').join("");
            }
        }
        const absBox = document.getElementById("attendance-absences");
        if (absBox) absBox.style.display = a.origin === "self" ? "" : "none";
    } catch (e) { /* additive */ }
    refreshNotifBadge();
}


// ================================
// TRIAL RECORD JOURNEY (v19 comment 6) + BY-TERM TRANSCRIPT (comment 8)
// ================================
const GRADE_OPTS = ["A+","A","A-","B+","B","B-","C+","C","C-","D+","D","D-","F","ABS","FF","P"];
let IS_TRIAL = false;
let JOURNEY_STATE = null;
let JOURNEY_TERM = { year: 1, type: "fall" };
let JOURNEY_DRAFT = {};
let JOURNEY_EMPTY_TERMS = new Set();
// Collapsible completed-courses builder (Yossef 2026-12-12): after he
// registers his old courses he does not need the builder on the page.
// Default: expanded for a brand-new student (no saved terms yet),
// collapsed when saved terms already exist. A manual toggle is
// remembered per user in localStorage; the auto default is cached
// for the page session only, so saving a first term mid-entry never
// collapses the builder under him.
let JOURNEY_BUILDER_OPEN = null;
let JOURNEY_BUILDER_USER = null;
function journeyBuilderKey() {
    return "journey-builder-open:"
        + ((typeof window !== "undefined" && window.CURRENT_USERNAME) || "");
}
function journeyBuilderResolve(hasSavedTerms) {
    const user = (typeof window !== "undefined"
                  && window.CURRENT_USERNAME) || "";
    if (JOURNEY_BUILDER_USER !== user) {
        JOURNEY_BUILDER_USER = user;
        JOURNEY_BUILDER_OPEN = null;
    }
    if (JOURNEY_BUILDER_OPEN === null) {
        let stored = null;
        try { stored = localStorage.getItem(journeyBuilderKey()); }
        catch (e) { /* storage unavailable: auto default */ }
        JOURNEY_BUILDER_OPEN = stored === "1" ? true
            : stored === "0" ? false : !hasSavedTerms;
    }
    return JOURNEY_BUILDER_OPEN;
}
function journeyToggleBuilder() {
    // Keep any in-progress selection: capture the draft, and the
    // picker DOM itself stays in place (only hidden), so re-expanding
    // shows the exact same checked courses and grades.
    if (document.querySelector(".j-comp")) journeyCaptureDraft();
    JOURNEY_BUILDER_OPEN = !JOURNEY_BUILDER_OPEN;
    try {
        localStorage.setItem(journeyBuilderKey(),
                             JOURNEY_BUILDER_OPEN ? "1" : "0");
    } catch (e) { /* session state still applies */ }
    const body = document.getElementById("journey-builder-body");
    const btn = document.getElementById("journey-builder-toggle");
    if (body) body.hidden = !JOURNEY_BUILDER_OPEN;
    if (btn) {
        btn.setAttribute("aria-expanded",
                         JOURNEY_BUILDER_OPEN ? "true" : "false");
        const action = btn.querySelector(".journey-builder-action");
        if (action) action.textContent = JOURNEY_BUILDER_OPEN
            ? "إخفاء" : "إظهار";
    }
}

// Collapsible current-term adding section (Yossef 2026-12-12, same
// treatment as the completed-courses builder): once he has chosen
// his current-term courses he does not need the picker on the page.
// Default: expanded when no current-term courses are chosen yet,
// collapsed when some already exist. A manual toggle is remembered
// per user under its OWN localStorage key; the auto default is
// cached for the page session only, so adding a first current
// course mid-entry never collapses the picker under him. The
// already-chosen courses list stays visible above the panel.
let JOURNEY_CURRENT_OPEN = null;
let JOURNEY_CURRENT_USER = null;
let JOURNEY_CURRENT_DRAFT = new Set();
function journeyCurrentKey() {
    return "journey-current-open:"
        + ((typeof window !== "undefined" && window.CURRENT_USERNAME) || "");
}
function journeyCurrentResolve(hasCurrentCourses) {
    const user = (typeof window !== "undefined"
                  && window.CURRENT_USERNAME) || "";
    if (JOURNEY_CURRENT_USER !== user) {
        JOURNEY_CURRENT_USER = user;
        JOURNEY_CURRENT_OPEN = null;
        JOURNEY_CURRENT_DRAFT = new Set();
    }
    if (JOURNEY_CURRENT_OPEN === null) {
        let stored = null;
        try { stored = localStorage.getItem(journeyCurrentKey()); }
        catch (e) { /* storage unavailable: auto default */ }
        JOURNEY_CURRENT_OPEN = stored === "1" ? true
            : stored === "0" ? false : !hasCurrentCourses;
    }
    return JOURNEY_CURRENT_OPEN;
}
function journeyCaptureCurrentDraft() {
    if (!document.querySelector(".j-cur")) return;
    JOURNEY_CURRENT_DRAFT = new Set();
    document.querySelectorAll(".j-cur:checked").forEach(cb =>
        JOURNEY_CURRENT_DRAFT.add(cb.value));
}
function journeyToggleCurrent() {
    // Keep any in-progress selection: capture it, and the picker DOM
    // itself stays in place (only hidden), so re-expanding shows the
    // exact same checked courses.
    journeyCaptureCurrentDraft();
    JOURNEY_CURRENT_OPEN = !JOURNEY_CURRENT_OPEN;
    try {
        localStorage.setItem(journeyCurrentKey(),
                             JOURNEY_CURRENT_OPEN ? "1" : "0");
    } catch (e) { /* session state still applies */ }
    const body = document.getElementById("journey-current-body");
    const btn = document.getElementById("journey-current-toggle");
    if (body) body.hidden = !JOURNEY_CURRENT_OPEN;
    if (btn) {
        btn.setAttribute("aria-expanded",
                         JOURNEY_CURRENT_OPEN ? "true" : "false");
        const action = btn.querySelector(".journey-builder-action");
        if (action) action.textContent = JOURNEY_CURRENT_OPEN
            ? "إخفاء" : "إظهار";
    }
}

function setupJourneyVisibility(profile) {
    IS_TRIAL = !!(profile && profile.origin === "self");
    if (IS_TRIAL) {
        // the journey REPLACES the free-form record entry for trials
        const manual = document.getElementById("record-manual");
        if (manual) manual.style.display = "none";
        loadJourney();
    }
    showRecordSection(RECORD_SECTION);
    applyAttendanceMode();
}


function applyAttendanceMode() {
    const abs = document.getElementById("attendance-absences");
    if (abs) abs.style.display = IS_TRIAL ? "" : "none";
}

async function loadJourney() {
    const body = document.getElementById("journey-body");
    if (!body) return;
    try {
        const data = await (await fetch(API_BASE + "/api/student/journey")).json();
        if (!data.success) { body.innerHTML = '<p style="color:var(--text-muted)">' + esc(data.error || "تعذر تحميل الرحلة") + '</p>'; return; }
        renderJourney(data.journey);
    } catch (e) { body.innerHTML = '<p style="color:var(--text-muted)">تعذر تحميل الرحلة</p>'; }
}


function gradeSelect(id, selected, onchange, cls) {
    return '<select id="' + id + '" class="' + (cls || "journey-inline-select") + '"' + (onchange ? ' onchange="' + onchange + '"' : '') + '>'
        + GRADE_OPTS.map(g => '<option' + (g === selected ? ' selected' : '') + '>' + g + '</option>').join("") + '</select>';
}

// Compact saved-record rows (Yossef 2026-12-12): the term is chosen
// ONCE in the group header — never repeated inside every course.
function journeyTermMeta(term) {
    const courses = term.courses || [];
    const hours = courses.reduce((a, e) => a + (Number(e.credit_hours) || 0), 0);
    let meta = courses.length + " مقرر · " + hours + " ساعة";
    const graded = courses.filter(e => e.credit_hours && e.points !== undefined && e.grade);
    const gh = graded.reduce((a, e) => a + Number(e.credit_hours), 0);
    if (gh > 0) {
        const gpa = graded.reduce((a, e) => a + Number(e.points || 0) * Number(e.credit_hours), 0) / gh;
        meta += " · معدل الفصل " + gpa.toFixed(2);
    }
    return meta;
}
function savedCourseRowHTML(e) {
    const code = e.course_code || "";
    return '<div class="course-card saved-course-row" data-code="' + esc(code) + '">'
        + '<span class="course-code-chip">' + esc(code) + '</span>'
        + '<bdi class="saved-course-name" dir="auto">' + esc(e.course_name || "") + '</bdi>'
        + '<span class="course-hours">' + (e.credit_hours || 0) + ' ساعة</span>'
        + (e.status === "failed" ? '<span class="saved-failed">راسب</span>' : '')
        + '<label class="saved-grade-label" for="j-saved-grade-' + esc(code) + '">التقدير</label>'
        + gradeSelect("j-saved-grade-" + code, e.grade,
                      "journeyGradeChanged('" + esc(code) + "', this)",
                      "saved-grade-select").replace("<select ",
                          '<select data-current="' + esc(e.grade || "") + '" ')
        + '<span class="saved-state" id="j-saved-state-' + esc(code) + '" aria-live="polite"></span>'
        + '<button type="button" class="saved-delete-btn" title="حذف ' + esc(code)
        + ' من السجل" aria-label="حذف ' + esc(code) + ' من السجل" '
        + 'onclick="journeyDeleteCompleted(\'' + esc(code) + '\')">✕</button>'
        + '</div>';
}
function journeyTermKey(year, type) { return year + ":" + type; }
function journeyTermOrder(year, type) { return year * 3 + ({ fall: 0, spring: 1, summer: 2 }[type] || 0); }
function journeyTermLabel(year, type) {
    return "السنة " + year + " — " + ({ fall: "فصل الخريف", spring: "فصل الربيع", summer: "الفصل الصيفي" }[type] || type);
}
function journeyCaptureDraft() {
    const key = journeyTermKey(JOURNEY_TERM.year, JOURNEY_TERM.type);
    const draft = {};
    document.querySelectorAll(".j-comp:checked").forEach(cb => {
        const grade = document.getElementById("j-grade-" + cb.value);
        draft[cb.value] = grade ? grade.value : "A";
    });
    if (Object.keys(draft).length) JOURNEY_DRAFT[key] = draft;
    else delete JOURNEY_DRAFT[key];
}
function journeyTermChanged() {
    journeyCaptureDraft();
    JOURNEY_TERM = {
        year: parseInt(document.getElementById("j-term-year").value, 10) || 1,
        type: document.getElementById("j-term-type").value || "fall"
    };
    if (JOURNEY_STATE) renderJourney(JOURNEY_STATE);
}
function journeyDraftChanged() {
    document.querySelectorAll("#journey-body .course-card.card-error")
        .forEach(card => card.classList.remove("card-error"));
    journeyCaptureDraft();
    updatePickerSummary("journey-completed-picker", "j-comp",
                        "journey-completed-summary");
}
function journeyCurrentChanged() {
    document.querySelectorAll("#journey-current-picker .course-card.card-error")
        .forEach(card => card.classList.remove("card-error"));
    journeyCaptureCurrentDraft();
    updatePickerSummary("journey-current-picker", "j-cur",
                        "journey-current-summary");
}


function renderJourney(j) {
    JOURNEY_STATE = j;
    const body = document.getElementById("journey-body");
    if (!body) return;
    const profile = j.profile || {};
    const currentTerm = profile.current_term || "";
    const currentCourses = Array.isArray(j.current_term) ? j.current_term : [];
    let h = "";
    h += '<div class="journey-section"><div class="journey-section-title">١) سجلك الأكاديمي مقسماً بالفصول</div>';
    const terms = (j.terms || []).slice();
    JOURNEY_EMPTY_TERMS.forEach(key => {
        const [y,t] = key.split(":");
        if (!terms.some(x => x.term_year === Number(y) && x.term_type === t)) {
            terms.push({ term_year: Number(y), term_type: t, term_label: journeyTermLabel(Number(y), t), courses: [] });
        }
    });
    terms.sort((a,b) => journeyTermOrder(a.term_year || 0, a.term_type || "fall") - journeyTermOrder(b.term_year || 0, b.term_type || "fall"));
    if (terms.length) {
        h += '<div class="bounded-list bounded-list-tall saved-terms">';
        terms.forEach(term => {
            const label = term.term_label || journeyTermLabel(term.term_year, term.term_type);
            h += '<section class="journey-term" data-term-key="'
                + esc(journeyTermKey(term.term_year || 0, term.term_type || "")) + '">'
                + '<div class="term-group-head"><div class="term-group-title">'
                + '<h5>' + esc(label) + '</h5>'
                + '<span class="term-group-meta" data-term-meta>'
                + esc(journeyTermMeta(term)) + '</span></div>'
                + '<span class="term-group-actions">'
                + '<button type="button" class="term-add-btn" '
                + 'onclick="journeyOpenTermAdd(' + (term.term_year || 0) + ', \''
                + esc(term.term_type || "") + '\')">إضافة مادة</button>'
                + '<button type="button" class="term-edit-btn" '
                + 'onclick="journeyOpenTermEdit(' + (term.term_year || 0) + ', \''
                + esc(term.term_type || "") + '\', ' + (term.courses || []).length
                + ')">تعديل الترم</button></span></div>';
            if (!term.courses || !term.courses.length) {
                h += '<p class="journey-note">فصل خالٍ — لا مقررات مسجلة فيه.</p>';
            } else {
                h += '<div class="saved-course-list">'
                    + term.courses.map(savedCourseRowHTML).join("") + '</div>';
            }
            h += '</section>';
        });
        h += '</div>';
    } else {
        h += '<p class="journey-note">لا توجد فصول مكتملة مسجلة بعد.</p>';
    }
    if (j.failed_not_retaken && j.failed_not_retaken.length) {
        h += '<p style="margin-top:8px"><strong>مواد رسبت فيها ولم تُعدها بعد:</strong> '
            + j.failed_not_retaken.map(e => esc(e.course_code) + ' (' + esc(e.grade) + ')').join("، ") + '</p>';
    }

    const selectedEarlier = new Set();
    const myOrder = journeyTermOrder(JOURNEY_TERM.year, JOURNEY_TERM.type);
    Object.entries(JOURNEY_DRAFT).forEach(([key, draft]) => {
        const [y,t] = key.split(":");
        if (journeyTermOrder(Number(y), t) < myOrder) Object.keys(draft).forEach(code => selectedEarlier.add(code));
    });
    const draftHere = JOURNEY_DRAFT[journeyTermKey(JOURNEY_TERM.year, JOURNEY_TERM.type)] || {};
    const pickable = (j.pickable_completed || []).filter(c => !selectedEarlier.has(c.code));
    const builderOpen = journeyBuilderResolve(
        (j.terms || []).some(t => t.courses && t.courses.length));
    h += '<div class="journey-builder">'
        + '<button type="button" class="journey-builder-toggle" '
        + 'id="journey-builder-toggle" aria-expanded="'
        + (builderOpen ? "true" : "false")
        + '" aria-controls="journey-builder-body" '
        + 'onclick="journeyToggleBuilder()">'
        + '<span class="journey-builder-title">إضافة فصل مكتمل</span>'
        + '<span class="journey-builder-hint">مواد أنهيتها في فصول سابقة بتقديراتها</span>'
        + '<span class="journey-builder-action">'
        + (builderOpen ? "إخفاء" : "إظهار") + '</span>'
        + '<span class="journey-builder-chevron" aria-hidden="true">▾</span>'
        + '</button>'
        + '<div class="journey-builder-body" id="journey-builder-body"'
        + (builderOpen ? "" : " hidden") + '>';
    h += '<div class="journey-term-picker">'
        + '<div class="form-group"><label>سنة الفصل المكتمل</label><select id="j-term-year" class="journey-inline-select" onchange="journeyTermChanged()">'
        + [1,2,3,4,5,6].map(y => '<option value="' + y + '"' + (JOURNEY_TERM.year === y ? " selected" : "") + '>السنة ' + y + '</option>').join("") + '</select></div>'
        + '<div class="form-group"><label>نوع الفصل</label><select id="j-term-type" class="journey-inline-select" onchange="journeyTermChanged()">'
        + [["fall","فصل الخريف"],["spring","فصل الربيع"],["summer","الفصل الصيفي"]].map(([v,l]) => '<option value="' + v + '"' + (JOURNEY_TERM.type === v ? " selected" : "") + '>' + l + '</option>').join("") + '</select></div>'
        + '</div>';
    h += '<p class="journey-note">اختر مقررات ' + esc(journeyTermLabel(JOURNEY_TERM.year, JOURNEY_TERM.type)) + ' وتقديراتها. المقرر المختار في فصل سابق لا يظهر في اختيارات الفصول اللاحقة، ويمكن حفظ الفصل خالياً.</p>';
    if (pickable.length) {
        h += coursePickerHTML("journey-completed-picker",
            pickable.map(c => courseCardHTML(c, {
                inputClass: "j-comp", selected: !!draftHere[c.code],
                onchange: "journeyDraftChanged()",
                extra: '<div class="course-card-controls"><label>التقدير</label>'
                    + gradeSelect("j-grade-" + c.code, draftHere[c.code] || "A", "journeyDraftChanged()")
                    + '</div>'
            })).join(""),
            '<div id="journey-completed-msg" class="picker-msg" role="alert"></div>'
            + '<span id="journey-completed-summary">المختار: 0 مقرر · 0 ساعة</span>'
            + '<span class="picker-actions">'
            + '<button class="check-btn" style="width:auto" onclick="journeyAddCompleted()"><span>حفظ مقررات هذا الفصل</span></button>'
            + '<button class="check-btn" style="width:auto; background:#eef2f7; color:var(--text)" onclick="journeySaveEmptyTerm()"><span>حفظ هذا الفصل خالياً</span></button>'
            + '</span>', true);
    } else {
        h += '<p style="color:var(--text-muted)">لا توجد مقررات متاحة للإضافة في هذا الفصل.</p>'
            + '<button class="check-btn" style="width:auto; background:#eef2f7; color:var(--text)" onclick="journeySaveEmptyTerm()"><span>حفظ هذا الفصل خالياً</span></button>';
    }
    h += '</div></div>';
    h += '</div>';

    h += '<div class="journey-section"><div class="journey-section-title">٢) مواد الفصل الحالي</div>';
    if (currentCourses.length) {
        h += '<div class="saved-course-list bounded-list">' + currentCourses.map(e =>
            '<div class="course-card saved-course-row" data-code="' + esc(e.course_code) + '">'
            + '<span class="course-code-chip">' + esc(e.course_code) + '</span>'
            + '<bdi class="saved-course-name" dir="auto">' + esc(e.course_name || "") + '</bdi>'
            + '<span class="course-hours">' + (e.credit_hours || 0) + ' ساعة</span>'
            + '<span class="saved-current-note">جارية</span>'
            + '<button type="button" class="saved-delete-btn" title="حذف '
            + esc(e.course_code) + ' من الفصل الحالي" aria-label="حذف '
            + esc(e.course_code) + ' من الفصل الحالي" '
            + 'onclick="journeyDeleteCompleted(\'' + esc(e.course_code)
            + '\')">✕</button></div>').join("") + '</div>';
    } else {
        h += '<p class="journey-note">لا توجد مواد مسجلة في الفصل الحالي بعد.</p>';
    }
    if (j.pickable_current && j.pickable_current.length) {
        const currentOpen = journeyCurrentResolve(currentCourses.length > 0);
        h += '<div class="journey-builder journey-current-add">'
            + '<button type="button" class="journey-builder-toggle" '
            + 'id="journey-current-toggle" aria-expanded="'
            + (currentOpen ? "true" : "false")
            + '" aria-controls="journey-current-body" '
            + 'onclick="journeyToggleCurrent()">'
            + '<span class="journey-builder-title">إضافة مقررات إلى الفصل الحالي</span>'
            + '<span class="journey-builder-hint">مواد مسجلها في الترم الجاري</span>'
            + '<span class="journey-builder-action">'
            + (currentOpen ? "إخفاء" : "إظهار") + '</span>'
            + '<span class="journey-builder-chevron" aria-hidden="true">▾</span>'
            + '</button>'
            + '<div class="journey-builder-body" id="journey-current-body"'
            + (currentOpen ? "" : " hidden") + '>'
            + coursePickerHTML("journey-current-picker",
                j.pickable_current.map(c => courseCardHTML(c, {
                    inputClass: "j-cur",
                    selected: JOURNEY_CURRENT_DRAFT.has(c.code),
                    onchange: "journeyCurrentChanged()"
                })).join(""),
                '<div id="journey-current-msg" class="picker-msg" role="alert"></div>'
                + '<span id="journey-current-summary">المختار: 0 مقرر · 0 ساعة</span>'
                + '<span class="picker-actions"><button class="check-btn" style="width:auto" onclick="journeyPickCurrent()"><span>إضافة المقررات المختارة إلى الفصل الحالي</span></button></span>',
                true)
            + '</div></div>';
    }
    if (currentCourses.length) {
        h += '<div class="journey-section"><div class="journey-section-title">٣) انتهى الفصل؟</div>'
            + '<div class="saved-course-list bounded-list">' + currentCourses.map(e =>
                '<div class="course-card saved-course-row" data-code="' + esc(e.course_code) + '">'
                + '<span class="course-code-chip">' + esc(e.course_code) + '</span>'
                + '<bdi class="saved-course-name" dir="auto">' + esc(e.course_name || "") + '</bdi>'
                + '<span class="course-hours">' + (e.credit_hours || 0) + ' ساعة</span>'
                + '<label class="saved-grade-label" for="j-end-' + esc(e.course_code) + '">التقدير</label>'
                + gradeSelect("j-end-" + e.course_code, "A", null, "saved-grade-select")
                + '</div>').join("") + '</div>'
            + '<button class="check-btn journey-end-btn" onclick="journeyEndTerm()"><span>الترم خلص — سجّل التقديرات وأنهِ الترم</span></button></div>';
    }
    h += '</div>';
    body.innerHTML = h;
    updatePickerSummary("journey-completed-picker", "j-comp",
                        "journey-completed-summary");
    updatePickerSummary("journey-current-picker", "j-cur",
                        "journey-current-summary");
    const absSel = document.getElementById("att-abs-course");
    if (absSel) absSel.innerHTML = currentCourses.length
        ? currentCourses.map(e => '<option value="' + esc(e.course_code) + '">' + esc(e.course_code) + ' — ' + esc(e.course_name || "") + '</option>').join("")
        : '<option value="">لا توجد مواد مسجلة في الفصل الحالي</option>';
}


// A save result must be visible where the student is looking: inside
// the sticky picker bar, as a toast, and (for rejections) on the
// offending course cards themselves. #journey-msg alone sits below the
// whole journey section — a rejected save there looked like the
// button did nothing (2026-12-12).
let journeyToastTimer = null;
function journeyShowMsg(text, isError, errorCodes) {
    ["journey-msg", "journey-completed-msg", "journey-current-msg"]
        .forEach(id => {
            const el = document.getElementById(id);
            if (el) {
                el.textContent = text;
                el.classList.toggle("picker-msg-error", !!isError);
                el.classList.toggle("picker-msg-ok", !isError);
            }
        });
    let toast = document.getElementById("journey-toast");
    if (!toast) {
        toast = document.createElement("div");
        toast.id = "journey-toast";
        toast.className = "journey-toast";
        toast.setAttribute("role", "alert");
        document.body.appendChild(toast);
    }
    toast.textContent = text;
    toast.classList.toggle("journey-toast-error", !!isError);
    toast.classList.add("show");
    clearTimeout(journeyToastTimer);
    journeyToastTimer = setTimeout(
        () => toast.classList.remove("show"), isError ? 9000 : 4500);
    document.querySelectorAll("#journey-body .course-card.card-error")
        .forEach(card => card.classList.remove("card-error"));
    if (isError && errorCodes && errorCodes.length) {
        let first = null;
        errorCodes.forEach(code => {
            const card = document.querySelector(
                '#journey-completed-picker .course-card[data-code="'
                + code + '"]')
                || document.querySelector(
                    '#journey-body .course-card[data-code="' + code + '"]');
            if (card) {
                card.classList.add("card-error");
                if (!first) first = card;
            }
        });
        if (first) first.scrollIntoView({ behavior: "smooth",
                                          block: "center" });
    }
}

async function journeyPost(url, payload) {
    try {
        const res = await fetch(API_BASE + url, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload) });
        const data = await res.json();
        if (!data.success) {
            const codes = (data.errors || [])
                .map(e => e.course_code).filter(Boolean);
            journeyShowMsg(data.error || "تعذر تنفيذ الخطوة", true, codes);
            return null;
        }
        dashLoaded = false; mapLoaded = false; planLoadedOnce = false;
        wiCourses = null; transcriptLoaded = false;
        if (data.journey) renderJourney(data.journey);
        loadRecord();
        // after re-render, so the inline bar message is not wiped
        journeyShowMsg(data.message
            || "تم الحفظ — ويمكنك تعديل السجل في أي وقت", false);
        return data;
    } catch (e) { journeyShowMsg("تعذر الاتصال بالخادم", true); return null; }
}
// Grade edits save immediately on change, with a subtle indicator
// next to the selector; a failed save reverts the selector and says
// so — an edit is never lost silently.
async function journeyGradeChanged(code, sel) {
    const prev = sel.dataset.current || sel.value;
    const state = document.getElementById("j-saved-state-" + code);
    sel.disabled = true;
    if (state) { state.textContent = "جارٍ الحفظ…"; state.className = "saved-state"; }
    try {
        const res = await fetch(API_BASE + "/api/student/journey/completed/" + encodeURIComponent(code), {
            method: "PUT", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ grade: sel.value }) });
        const data = await res.json();
        if (!data.success) throw new Error(data.error || "تعذر حفظ التقدير");
        sel.dataset.current = sel.value;
        dashLoaded = false; mapLoaded = false; planLoadedOnce = false; transcriptLoaded = false;
        if (data.journey) {
            JOURNEY_STATE = data.journey;
            const term = (data.journey.terms || []).find(t =>
                (t.courses || []).some(e => e.course_code === code));
            const row = sel.closest(".journey-term");
            const meta = row ? row.querySelector("[data-term-meta]") : null;
            if (term && meta) meta.textContent = journeyTermMeta(term);
        }
        loadRecord();
        if (state) {
            state.textContent = "تم الحفظ ✓";
            state.className = "saved-state saved-state-ok";
            setTimeout(() => { if (state.textContent === "تم الحفظ ✓") state.textContent = ""; }, 3000);
        }
    } catch (e) {
        sel.value = prev;
        if (state) { state.textContent = "لم يُحفظ"; state.className = "saved-state saved-state-error"; }
        journeyShowMsg("لم يُحفظ تقدير " + code + ": "
            + (e && e.message ? e.message : "تعذر الاتصال بالخادم"), true, [code]);
    } finally {
        sel.disabled = false;
    }
}

// One «تعديل الترم» per term group: a small window moves ALL courses
// of the group to the chosen year/term at once.
let JOURNEY_TERM_EDIT = null;
function journeyOpenTermEdit(year, type, count) {
    JOURNEY_TERM_EDIT = { from_year: year, from_type: type, count: count || 0 };
    const modal = document.getElementById("term-edit-modal");
    if (!modal) return;
    const from = (year && type) ? journeyTermLabel(year, type) : "فصول سابقة";
    setText("term-edit-from", "الفصل الحالي للمجموعة: " + from
        + (count ? " (" + count + " مقرر سيُنقل معاً)" : " (فصل خالٍ)"));
    const ySel = document.getElementById("term-edit-year");
    const tSel = document.getElementById("term-edit-type");
    if (ySel) ySel.value = String(year >= 1 && year <= 6 ? year : 1);
    if (tSel) tSel.value = type || "fall";
    setText("term-edit-msg", "");
    modal.style.display = "flex";
    modal.classList.add("active");
    if (ySel) ySel.focus();
}
function journeyCloseTermEdit() {
    const modal = document.getElementById("term-edit-modal");
    if (modal) { modal.style.display = "none"; modal.classList.remove("active"); }
    JOURNEY_TERM_EDIT = null;
}
async function journeySaveTermEdit() {
    if (!JOURNEY_TERM_EDIT) return;
    const toYear = parseInt(document.getElementById("term-edit-year").value, 10);
    const toType = document.getElementById("term-edit-type").value;
    const msg = document.getElementById("term-edit-msg");
    const btn = document.getElementById("term-edit-save");
    const from = JOURNEY_TERM_EDIT;
    if (!from.count) {
        // empty term lives only in the page session: move its key
        JOURNEY_EMPTY_TERMS.delete(journeyTermKey(from.from_year, from.from_type));
        JOURNEY_EMPTY_TERMS.add(journeyTermKey(toYear, toType));
        journeyCloseTermEdit();
        if (JOURNEY_STATE) renderJourney(JOURNEY_STATE);
        journeyShowMsg("تم تعديل الفصل الخالي إلى "
            + journeyTermLabel(toYear, toType), false);
        return;
    }
    if (btn) btn.disabled = true;
    try {
        const res = await fetch(API_BASE + "/api/student/journey/term/move", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ from_year: from.from_year,
                from_type: from.from_type, to_year: toYear, to_type: toType }) });
        const data = await res.json();
        if (!data.success) {
            // visible inside the window itself, named per course
            if (msg) msg.textContent = data.error || "تعذر تعديل الترم";
            const codes = (data.errors || []).map(e => e.course_code).filter(Boolean);
            journeyShowMsg(data.error || "تعذر تعديل الترم", true, codes);
            return;
        }
        dashLoaded = false; mapLoaded = false; planLoadedOnce = false; transcriptLoaded = false;
        journeyCloseTermEdit();
        if (data.journey) renderJourney(data.journey);
        loadRecord();
        journeyShowMsg(data.message || "تم تعديل الترم", false);
    } catch (e) {
        if (msg) msg.textContent = "تعذر الاتصال بالخادم — لم يُعدَّل الترم";
    } finally {
        if (btn) btn.disabled = false;
    }
}


// «إضافة مادة» per saved term group (Yossef 2026-12-12: «المفروض
// يكون فيها اضافة مادة علشان لو نسيت ماده»): a small window scoped
// to THAT term — search + pick ONE forgotten course + grade. The list
// is pickable_completed, so courses already on the record (any term)
// and other specializations' courses never appear; the existing
// /completed endpoint re-validates duplicates + prerequisite order.
let JOURNEY_TERM_ADD = null;
function journeyOpenTermAdd(year, type) {
    JOURNEY_TERM_ADD = { year: year || 0, type: type || "", selected: "" };
    const modal = document.getElementById("term-add-modal");
    if (!modal) return;
    const label = (year && type) ? journeyTermLabel(year, type)
                                 : "فصول سابقة";
    setText("term-add-scope", "إضافة مقرر نسيته إلى: " + label);
    const search = document.getElementById("term-add-search");
    if (search) search.value = "";
    setText("term-add-msg", "");
    const grade = document.getElementById("term-add-grade");
    if (grade && !grade.innerHTML) {
        grade.innerHTML = GRADE_OPTS.map(g =>
            '<option' + (g === "A" ? " selected" : "") + '>' + g
            + '</option>').join("");
    }
    if (grade) grade.value = "A";
    const pickable = (JOURNEY_STATE && JOURNEY_STATE.pickable_completed)
        || [];
    const list = document.getElementById("term-add-list");
    if (list) {
        list.innerHTML = pickable.length ? pickable.map(c =>
            '<label class="term-add-row" data-search="'
            + esc((c.code + " " + (c.name || "")).toLowerCase())
            + '" data-code="' + esc(c.code) + '">'
            + '<input type="radio" name="term-add-course" value="'
            + esc(c.code) + '" onchange="journeySelectTermAdd(\''
            + esc(c.code) + '\')">'
            + '<span class="course-code-chip">' + esc(c.code) + '</span>'
            + '<bdi class="saved-course-name" dir="auto">'
            + esc(c.name || "") + '</bdi>'
            + '<span class="course-hours">' + (c.credit_hours || 0)
            + ' ساعة</span>'
            + (c.eligible === false
               && (c.missing_prerequisites || []).length
               ? '<span class="term-add-note">متطلبات سابقة ناقصة: '
                 + esc(c.missing_prerequisites.join("، ")) + '</span>'
               : '')
            + '</label>').join("")
            : '<p class="journey-note">لا توجد مقررات متاحة للإضافة — '
              + 'كل مقررات تخصصك مسجلة في سجلك بالفعل.</p>';
    }
    const btn = document.getElementById("term-add-save");
    if (btn) btn.disabled = true;
    modal.style.display = "flex";
    modal.classList.add("active");
    if (search) search.focus();
}
function journeySelectTermAdd(code) {
    if (!JOURNEY_TERM_ADD) return;
    JOURNEY_TERM_ADD.selected = code;
    setText("term-add-msg", "");
    document.querySelectorAll("#term-add-list .term-add-row")
        .forEach(row => row.classList.toggle(
            "selected", row.dataset.code === code));
    const btn = document.getElementById("term-add-save");
    if (btn) btn.disabled = !code;
}
function journeyFilterTermAdd(input) {
    const q = (input.value || "").trim().toLowerCase();
    document.querySelectorAll("#term-add-list .term-add-row")
        .forEach(row => {
            row.style.display = (!q
                || (row.dataset.search || "").includes(q)) ? "" : "none";
        });
}
function journeyCloseTermAdd() {
    const modal = document.getElementById("term-add-modal");
    if (modal) { modal.style.display = "none"; modal.classList.remove("active"); }
    JOURNEY_TERM_ADD = null;
}
async function journeySaveTermAdd() {
    if (!JOURNEY_TERM_ADD) return;
    const msg = document.getElementById("term-add-msg");
    const code = JOURNEY_TERM_ADD.selected;
    if (!code) {
        if (msg) msg.textContent = "اختر المادة التي نسيتها أولاً";
        return;
    }
    const gradeEl = document.getElementById("term-add-grade");
    const btn = document.getElementById("term-add-save");
    const scope = JOURNEY_TERM_ADD;
    if (btn) btn.disabled = true;
    try {
        const res = await fetch(API_BASE + "/api/student/journey/completed", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                term_year: scope.year, term_type: scope.type,
                items: [{ course_code: code,
                          grade: gradeEl ? gradeEl.value : "A",
                          term_year: scope.year,
                          term_type: scope.type }] }) });
        const data = await res.json();
        if (!data.success) {
            // visible INSIDE the window, named per course; nothing added
            if (msg) msg.textContent = data.error || "تعذرت إضافة المادة";
            document.querySelectorAll("#term-add-list .term-add-row")
                .forEach(row => row.classList.toggle(
                    "card-error", row.dataset.code === code));
            return;
        }
        dashLoaded = false; mapLoaded = false; planLoadedOnce = false;
        wiCourses = null; transcriptLoaded = false;
        JOURNEY_EMPTY_TERMS.delete(
            journeyTermKey(scope.year, scope.type));
        journeyCloseTermAdd();
        if (data.journey) renderJourney(data.journey);
        loadRecord();
        journeyShowMsg("تمت إضافة " + code + " إلى "
            + ((scope.year && scope.type)
               ? journeyTermLabel(scope.year, scope.type)
               : "فصول سابقة"), false);
    } catch (e) {
        if (msg) msg.textContent = "تعذر الاتصال بالخادم — لم تُضف المادة";
    } finally {
        if (btn && JOURNEY_TERM_ADD) btn.disabled = !JOURNEY_TERM_ADD.selected;
    }
}

async function journeyDeleteCompleted(code) {
    if (!confirm("حذف " + code + " من سجلك؟ يمكنك إضافته من جديد بعد الحذف.")) return;
    try {
        const res = await fetch(API_BASE + "/api/student/journey/completed/" + encodeURIComponent(code), { method: "DELETE" });
        const data = await res.json();
        if (!data.success) { journeyShowMsg(data.error || "تعذر حذف المقرر", true, [code]); return; }
        dashLoaded = false; mapLoaded = false; planLoadedOnce = false; wiCourses = null; transcriptLoaded = false;
        if (data.journey) renderJourney(data.journey);
        loadRecord();
        journeyShowMsg("تم حذف " + code + " من السجل", false);
    } catch (e) { journeyShowMsg("تعذر الاتصال بالخادم", true); }
}


async function journeyAddCompleted() {
    journeyCaptureDraft();
    const key = journeyTermKey(JOURNEY_TERM.year, JOURNEY_TERM.type);
    const draft = JOURNEY_DRAFT[key] || {};
    const items = Object.entries(draft).map(([course_code, grade]) => ({
        course_code, grade,
        term_year: JOURNEY_TERM.year,
        term_type: JOURNEY_TERM.type
    }));
    if (!items.length) {
        journeyShowMsg("اختر مقرراً واحداً على الأقل، أو استخدم «حفظ هذا الفصل خالياً»", true);
        return;
    }
    const data = await journeyPost("/api/student/journey/completed", {
        items, term_year: JOURNEY_TERM.year, term_type: JOURNEY_TERM.type
    });
    if (data) {
        delete JOURNEY_DRAFT[key];
        JOURNEY_EMPTY_TERMS.delete(key);
        // journeyPost already re-rendered + showed the confirmation
    }
}
async function journeySaveEmptyTerm() {
    journeyCaptureDraft();
    const key = journeyTermKey(JOURNEY_TERM.year, JOURNEY_TERM.type);
    if (JOURNEY_DRAFT[key] && Object.keys(JOURNEY_DRAFT[key]).length) {
        journeyShowMsg("هذا الفصل فيه مقررات مختارة — احفظها أولاً أو ألغِ اختيارها قبل حفظه خالياً", true);
        return;
    }
    const data = await journeyPost("/api/student/journey/completed", {
        items: [], term_year: JOURNEY_TERM.year, term_type: JOURNEY_TERM.type
    });
    if (data) {
        JOURNEY_EMPTY_TERMS.add(key);
        if (data.journey) renderJourney(data.journey);
        journeyShowMsg("تم حفظ " + journeyTermLabel(JOURNEY_TERM.year, JOURNEY_TERM.type) + " خالياً", false);
    }
}

async function journeyPickCurrent() {
    const codes = [];
    document.querySelectorAll(".j-cur:checked").forEach(cb => codes.push(cb.value));
    if (!codes.length) {
        journeyShowMsg("اختر مادة واحدة على الأقل للترم الحالي", true);
        return;
    }
    const data = await journeyPost("/api/student/journey/current",
                                   { course_codes: codes });
    if (data) JOURNEY_CURRENT_DRAFT = new Set();
}

function journeyEndTerm() {
    const grades = {};
    document.querySelectorAll('[id^="j-end-"]').forEach(sel => {
        grades[sel.id.slice(6)] = sel.value;
    });
    journeyPost("/api/student/journey/end-term", { grades });
}

async function saveAbsences() {
    const msg = document.getElementById("att-abs-msg");
    try {
        const res = await fetch(API_BASE + "/api/student/attendance/absences", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                course_code: document.getElementById("att-abs-course").value,
                session_type: document.getElementById("att-abs-type").value,
                absences: parseInt(document.getElementById("att-abs-count").value || "0", 10)
            }) });
        const data = await res.json();
        msg.textContent = data.success ? "تم حفظ الغياب وحساب نسبتك تلقائياً" : (data.error || "تعذر الحفظ");
        if (data.success) {
            if (typeof data.attendance_rate === "number" && PROFILE_DATA) PROFILE_DATA.attendance_rate = data.attendance_rate;
            loadStudentExtras();
        }
    } catch (e) { msg.textContent = "تعذر الاتصال بالخادم"; }
}

let transcriptLoaded = false;
async function toggleTranscript() {
    const view = document.getElementById("transcript-view");
    if (!view) return;
    if (view.style.display !== "none") { view.style.display = "none"; return; }
    view.style.display = "";
    if (transcriptLoaded) return;
    try {
        const data = await (await fetch(API_BASE + "/api/student/transcript")).json();
        if (!data.success) { view.innerHTML = '<p style="color:var(--text-muted)">' + esc(data.error || "") + '</p>'; return; }
        let h = '<p><strong>المعدل التراكمي: ' + data.cumulative_gpa + '</strong> — إجمالي الساعات المنجزة: ' + data.total_hours + ' ساعة</p>';
        h += data.terms.map(t =>
            '<div style="margin-top:10px"><h4>' + esc(t.term) + ' — معدل الترم: '
            + (t.term_gpa === null ? "—" : t.term_gpa) + ' (' + t.passed_hours + ' ساعة منجزة)</h4>'
            + t.courses.map(e => '<div style="padding:3px 0"><strong>' + esc(e.course_code) + '</strong> — '
                + esc(e.course_name || "") + ': ' + (e.status === "in_progress" ? "جارية" : esc(e.grade)) + '</div>').join("")
            + '</div>').join("");
        view.innerHTML = h;
        transcriptLoaded = true;
    } catch (e) { view.innerHTML = '<p style="color:var(--text-muted)">تعذر تحميل السجل بالترمات</p>'; }
}

async function refreshNotifBadge() {
    try {
        const n = await (await fetch(API_BASE + "/api/student/notifications")).json();
        const badge = document.getElementById("notif-badge");
        if (badge) {
            badge.style.display = n.unread > 0 ? "inline-block" : "none";
            badge.textContent = n.unread || "";
        }
        return n;
    } catch (e) { return null; }
}

async function loadMyData() {
    const n = await refreshNotifBadge();
    const nl = document.getElementById("notifications-list");
    if (nl && n) {
        nl.innerHTML = (n.notifications && n.notifications.length)
            ? n.notifications.map(x =>
                '<div style="border-bottom:1px solid rgba(15,23,42,0.07); padding:8px 0;'
                + (x.is_read ? '' : ' font-weight:600') + '">'
                + esc(x.title) + '<br><span style="color:var(--text-muted); font-size:0.85rem">'
                + esc(x.body) + '</span></div>').join("")
            : '<p style="color:var(--text-muted)">لا توجد إشعارات.</p>';
    }
    try {
        const w = await (await fetch(API_BASE + "/api/student/warnings")).json();
        const wl = document.getElementById("my-warnings-list");
        if (wl) {
            wl.innerHTML = (w.warnings && w.warnings.length)
                ? w.warnings.map(x =>
                    '<div style="border:1px solid #f3c1c1; background:#fdf3f3; border-radius:10px; padding:10px 12px; margin-bottom:10px">'
                    + '<strong>' + esc(x.title) + '</strong> — الحالة: '
                    + (x.status === "acknowledged" ? "تم التوقيع والتسليم (" + esc(x.ack_name) + ")" : "بانتظار التوقيع والتسليم")
                    + '<br><span style="white-space:pre-wrap">' + esc(x.content) + '</span>'
                    + '<br><a href="/student/warning/' + x.id + '" target="_blank">فتح نسخة الطباعة</a>'
                    + (x.status !== "acknowledged"
                        ? '<div style="margin-top:8px"><input type="text" id="ack-name-' + x.id + '" placeholder="اكتب اسمك الكامل للتوقيع" style="padding:8px 10px; border:1px solid #dbe3ec; border-radius:8px; min-height:44px"> '
                          + '<button class="check-btn" onclick="ackWarning(' + x.id + ')"><span>توقيع وتسليم</span></button></div>'
                        : '')
                    + '</div>').join("")
                : '<p style="color:var(--text-muted)">لا توجد إنذارات رسمية مسجلة عليك.</p>';
        }
    } catch (e) { /* additive */ }
    try {
        const d = await (await fetch(API_BASE + "/api/student/dates")).json();
        const dl = document.getElementById("my-dates-list");
        if (dl) {
            dl.innerHTML = (d.dates && d.dates.length)
                ? d.dates.map(x =>
                    '<div style="border-bottom:1px solid rgba(15,23,42,0.07); padding:8px 0">'
                    + '<strong>' + esc(x.occurs_on) + '</strong> — ' + esc(x.title)
                    + (x.course_code ? ' (' + esc(x.course_code) + ')' : '')
                    + (x.time_text ? ' — ' + esc(x.time_text) : '')
                    + (x.location ? ' — ' + esc(x.location) : '')
                    + (x.details ? '<br><span style="color:var(--text-muted)">' + esc(x.details) + '</span>' : '')
                    + '</div>').join("")
                : '<p style="color:var(--text-muted)">لا توجد مواعيد مسجلة تخصك حالياً.</p>';
        }
        const ns = document.getElementById("next-steps");
        if (ns && d.next_steps) {
            ns.innerHTML = d.next_steps.map(s => '<div style="padding:5px 0">— ' + esc(s) + '</div>').join("");
        }
    } catch (e) { /* additive */ }
}

async function ackWarning(id) {
    const input = document.getElementById("ack-name-" + id);
    const name = input ? input.value.trim() : "";
    if (name.length < 5) { alert("اكتب اسمك الكامل للتوقيع"); return; }
    const res = await fetch(API_BASE + "/api/student/warnings/" + id + "/acknowledge", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ signature_name: name })
    });
    const data = await res.json();
    if (!data.success) { alert(data.error || "فشل التسليم"); return; }
    loadMyData();
}

async function markAllRead() {
    await fetch(API_BASE + "/api/student/notifications/read", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({})
    });
    loadMyData();
}

// ─── Modal accessibility (post-judging review 2026-12-10) ───────────────────
// Escape closes the open modal; Tab cycles focus inside it; opening a modal
// moves focus to its first field.
(function () {
  function openModal() {
    return document.querySelector(".modal-overlay.active");
  }
  function closeClosable(modal) {
    // R2-3: only closable popups (settings) close via ✕/Esc/outside
    // click, returning to the page he was on; the auth gate never does.
    if (!modal || !modal.dataset.closable) return false;
    if (modal.id === "settings-modal") closeSettings();
    else if (modal.id === "term-add-modal") journeyCloseTermAdd();
    else if (modal.id === "term-edit-modal") journeyCloseTermEdit();
    else {
      modal.classList.remove("active");
      if (modal.style.display === "flex") modal.style.display = "none";
    }
    return true;
  }
  document.addEventListener("click", function (e) {
    if (e.target && e.target.classList
        && e.target.classList.contains("modal-overlay")) {
      closeClosable(e.target);
    }
  });
  document.addEventListener("keydown", function (e) {
    const modal = openModal();
    if (!modal) return;
    if (e.key === "Escape") {
      closeClosable(modal);
      return;
    }
    if (e.key !== "Tab") return;
    const focusables = modal.querySelectorAll(
      'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])');
    const visible = Array.from(focusables).filter(el => el.offsetParent !== null);
    if (!visible.length) return;
    const first = visible[0], last = visible[visible.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault(); last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault(); first.focus();
    }
  });
  const observer = new MutationObserver(function (mutations) {
    for (const m of mutations) {
      const el = m.target;
      if (el.classList && el.classList.contains("modal-overlay")
          && el.classList.contains("active")) {
        const first = el.querySelector("input, select, textarea, button");
        if (first) setTimeout(() => first.focus(), 50);
      }
    }
  });
  document.querySelectorAll(".modal-overlay").forEach(el =>
    observer.observe(el, { attributes: true, attributeFilter: ["class"] }));
})();
