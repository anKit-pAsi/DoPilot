/* ==========================================
   INKLUR CONFIG
========================================== */

const API_BASE = "";
const CONTACT_EMAIL = "build@inklur.ai";
const MAX_HISTORY_ITEMS = 40;
const EMAIL_POLL_INTERVAL_MS = 60_000;

let chatHistory = readMigratedJSON("inklur_history", "dopilot_history", []);
let currentUser = getPublicUser(
    readMigratedJSON("inklur_user", "dopilot_user", null)
);
let currentPendingAction = null;
let currentApprovalId = null;
let currentTaskId = null;
let taskProgressTimer = null;
let currentContacts = [];
let selectedContactEmail = null;
let pendingIncomingEmail = null;
let pendingDirectEmail = null;
let pendingEmailPrompt = "";
let pendingManualRecipientEmail = "";
let isExecuting = false;
let isSendingEmail = false;
let isCheckingEmail = false;
let emailPollTimer = null;
let toastTimer = null;
let previousFocus = null;
let gmailConnected = false;
let gmailAddress = null;

if (!Array.isArray(chatHistory)) {
    chatHistory = [];
}

/* ==========================================
   STORAGE & API HELPERS
========================================== */

function readMigratedJSON(newKey, legacyKey, fallback) {
    try {
        let raw = localStorage.getItem(newKey);

        if (!raw && legacyKey) {
            raw = localStorage.getItem(legacyKey);
            if (raw) localStorage.setItem(newKey, raw);
        }

        if (legacyKey) localStorage.removeItem(legacyKey);
        return raw ? JSON.parse(raw) : fallback;
    } catch {
        return fallback;
    }
}

function safeSave(key, value) {
    try {
        if (value === null || value === undefined) {
            localStorage.removeItem(key);
        } else {
            localStorage.setItem(key, JSON.stringify(value));
        }
    } catch {
        console.warn("Browser storage is unavailable.");
    }
}

function taskStorageKey() {
    return currentUser && currentUser.id !== null
        ? "inklur_active_task_" + String(currentUser.id)
        : null;
}

function persistCurrentTaskId() {
    const key = taskStorageKey();
    if (!key) return;

    try {
        if (typeof currentTaskId === "string" && currentTaskId.length <= 100) {
            localStorage.setItem(key, currentTaskId);
        } else {
            localStorage.removeItem(key);
        }
    } catch {
        console.warn("Task recovery storage is unavailable.");
    }
}

function restoreStoredTaskId() {
    const key = taskStorageKey();
    if (!key) return;

    try {
        const value = localStorage.getItem(key);
        currentTaskId = (
            typeof value === "string" && value.length > 0 && value.length <= 100
        ) ? value : null;
    } catch {
        currentTaskId = null;
    }
}

function getPublicUser(user) {
    if (!user || typeof user !== "object" || typeof user.email !== "string") {
        return null;
    }

    // Never retain access tokens in browser storage.
    return {
        id: user.id ?? null,
        name: typeof user.name === "string" ? user.name : "",
        email: user.email
    };
}

function savePublicUser(user) {
    currentUser = getPublicUser(user);
    safeSave("inklur_user", currentUser);
}

function clearPublicUser() {
    currentUser = null;

    // Prevent notifications from one account appearing in another account.
    pendingIncomingEmail = null;
    incomingEmails = [];
    dismissedIncomingEmailIds = new Set();
    clearEmailWorkspace();

    try {
        localStorage.removeItem("inklur_user");
        localStorage.removeItem("dopilot_user");
    } catch {
        // Storage may be disabled.
    }
}

function escapeHTML(value) {
    if (value === null || value === undefined) return "";

    return String(value)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function friendlyNetworkError(error) {
    if (error?.name === "AbortError") {
        return "The request took too long. Please try again.";
    }
    if (error instanceof TypeError) {
        return "Could not reach the Inklur server. Please try again.";
    }
    return error?.message || "Something went wrong. Please try again.";
}

async function apiRequest(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(
        () => controller.abort(),
        options.timeoutMs || 30_000
    );
    const headers = { Accept: "application/json" };
    const fetchOptions = {
        method: options.method || "POST",
        headers,
        credentials: "include",
        signal: controller.signal
    };

    if (options.body !== undefined) {
        headers["Content-Type"] = "application/json";
        fetchOptions.body = JSON.stringify(options.body);
    }

    try {
        const response = await fetch(`${API_BASE}${path}`, fetchOptions);
        let data = null;

        try {
            data = await response.json();
        } catch {
            // Handle invalid or empty JSON below.
        }

        if (response.status === 401 && currentUser) {
            handleSessionExpired();
        }

        if (!response.ok) {
            const error = new Error(
                data?.message ||
                data?.error ||
                `Request failed (HTTP ${response.status}).`
            );
            error.status = response.status;
            error.data = data;
            throw error;
        }

        if (!data || typeof data !== "object") {
            throw new Error("The server returned an invalid response.");
        }

        return data;
    } finally {
        clearTimeout(timeout);
    }
}

function postJSON(path, body = {}, timeoutMs = 30_000) {
    return apiRequest(path, { method: "POST", body, timeoutMs });
}

function getJSON(path, timeoutMs = 15_000) {
    return apiRequest(path, { method: "GET", timeoutMs });
}

/* ==========================================
   TASK PROGRESS POLLING
========================================== */

function stopTaskProgressPolling() {
    if (taskProgressTimer !== null) {
        window.clearInterval(taskProgressTimer);
        taskProgressTimer = null;
    }
}

function startTaskProgressPolling() {
    if (!currentTaskId) return;

    stopTaskProgressPolling();

    const updateProgress = async () => {
        const taskId = currentTaskId;

        if (!taskId) {
            stopTaskProgressPolling();
            return;
        }

        try {
            const result = await getJSON(
                "/api/task-progress/" + encodeURIComponent(taskId)
            );

            if (!result || result.success !== true) return;
            if (currentTaskId !== taskId) return;

            const progress = document.getElementById("taskProgressMessage");
            const events = Array.isArray(result.events) ? result.events : [];
            const latest = events.length ? events[0] : null;

            if (progress && latest && typeof latest.message === "string") {
                progress.textContent = latest.message;
            }

            if ([
                "completed",
                "failed",
                "cancelled",
                "expired"
            ].includes(result.status)) {
                if (currentTaskId === taskId) {
                    currentTaskId = null;
                    persistCurrentTaskId();
                }
                stopTaskProgressPolling();
                return;
            }

            if ([
                "waiting_approval",
                "verification_required",
                "interrupted"
            ].includes(result.status)) {
                stopTaskProgressPolling();
            }
        } catch (error) {
            // Progress polling must never interrupt task execution.
        }
    };

    updateProgress();
    taskProgressTimer = window.setInterval(updateProgress, 1500);
}



async function restoreTaskRecovery() {
    try {
        const result = await getJSON("/api/task-recovery");
        const tasks = Array.isArray(result.tasks) ? result.tasks : [];

        if (result.success && tasks.length > 0) {
            currentTaskId = tasks[0].task_id || currentTaskId;
            persistCurrentTaskId();

            showToast(
                "A browser task was interrupted by a server restart. "
                + "Its old approval will not be reused. Review the page "
                + "before trying the task again.",
                7500
            );
        }
    } catch (error) {
        console.warn("Task recovery check could not be completed.");
    }
}

function newIdempotencyKey() {
    return window.crypto?.randomUUID
        ? window.crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function handleSessionExpired() {
    const hadUser = Boolean(currentUser);
    clearPublicUser();
    stopEmailPolling();
    updateNavUI();

    if (hadUser) {
        showToast("🔒 Your session expired. Please log in again.", 4500);
    }
}

/* ==========================================
   STARTUP
========================================== */

document.addEventListener("DOMContentLoaded", async () => {
    injectRuntimeStyles();
    renderHistoryList();
    updateNavUI();
    initAutoResizeTextarea();
    initMailtoLinks();
    initModalControls();
    initMobileNav();
    await restoreSession();
    handleGmailCallbackNotice();
});


function setWorkspaceAccess(isAuthenticated) {
    const input = document.getElementById("userInput");
    const executeButton = document.querySelector(".send-btn");
    const notice = document.getElementById("workspaceAuthNotice");

    if (input) {
        input.disabled = false;
        input.placeholder = "Tell Inklur what you want to do...";
        input.setAttribute("aria-disabled", "false");
    }

    if (executeButton) {
        executeButton.disabled = false;
        executeButton.setAttribute("aria-disabled", "false");
    }

    if (notice) {
        notice.style.display = isAuthenticated ? "none" : "block";
    }
}

async function restoreSession() {
    try {
        const result = await getJSON("/api/me");

        if (result.success && result.user) {
            savePublicUser(result.user);
            setWorkspaceAccess(true);
            updateNavUI();
            restoreStoredTaskId();
            await restoreTaskRecovery();
            if (currentTaskId) startTaskProgressPolling();
            startEmailPolling();
            return;
        }
    } catch {
        // No active session. The user can log in normally.
    }

    clearPublicUser();
    setWorkspaceAccess(false);
    updateNavUI();
}

/* ==========================================
   TOAST & RUNTIME STYLES
========================================== */

function injectRuntimeStyles() {
    if (document.getElementById("inklur-runtime-styles")) return;

    const style = document.createElement("style");
    style.id = "inklur-runtime-styles";
    style.textContent = `
        .glass-card {
            background: rgba(15, 23, 42, .85);
            border: 1px solid rgba(255, 255, 255, .1);
            border-radius: 12px;
            padding: 14px 16px;
            color: #e2e8f0;
            line-height: 1.8;
            overflow-wrap: anywhere;
        }
        .history-item {
            padding: 8px 12px;
            border-radius: 8px;
            color: #cbd5e1;
            font-size: 14px;
            overflow-wrap: anywhere;
        }
        .inklur-toast {
            position: fixed;
            left: 50%;
            bottom: 28px;
            transform: translateX(-50%) translateY(20px);
            background: #0f172a;
            border: 1px solid #6366f1;
            color: #f8fafc;
            padding: 12px 20px;
            border-radius: 12px;
            font-size: 14px;
            line-height: 1.5;
            text-align: center;
            max-width: calc(100% - 32px);
            box-shadow: 0 10px 30px rgba(0, 0, 0, .5);
            z-index: 10000;
            opacity: 0;
            pointer-events: none;
            transition: opacity .25s ease, transform .25s ease;
        }
        .inklur-toast.show {
            opacity: 1;
            transform: translateX(-50%) translateY(0);
        }
        .action-card button:disabled {
            opacity: .6;
            cursor: not-allowed;
        }
        @media (prefers-reduced-motion: reduce) {
            .inklur-toast { transition: none; }
        }
    `;
    document.head.appendChild(style);
}

function showToast(message, duration = 3500) {
    let toast = document.getElementById("inklurToast");

    if (!toast) {
        toast = document.createElement("div");
        toast.id = "inklurToast";
        toast.className = "inklur-toast";
        toast.setAttribute("role", "status");
        toast.setAttribute("aria-live", "polite");
        document.body.appendChild(toast);
    }

    toast.textContent = message;
    void toast.offsetWidth;
    toast.classList.add("show");

    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("show"), duration);
}

/* ==========================================
   NAVIGATION, PRICING & MAIL LINKS
========================================== */

function scrollToPrompt() {
    const input = document.getElementById("userInput");
    if (!input) return;

    input.scrollIntoView({ behavior: "smooth", block: "center" });
    setTimeout(() => input.focus(), 300);
}

function toggleMobileNav(forceState) {
    const nav = document.getElementById("primaryNav");
    const button = document.querySelector(".mobile-menu-toggle");
    if (!nav || !button) return;

    const open = typeof forceState === "boolean"
        ? forceState
        : !nav.classList.contains("is-open");

    nav.classList.toggle("is-open", open);
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute(
        "aria-label",
        open ? "Close navigation menu" : "Open navigation menu"
    );
}

function initMobileNav() {
    const nav = document.getElementById("primaryNav");
    if (!nav) return;

    nav.addEventListener("click", (event) => {
        if (event.target instanceof Element && event.target.closest("a")) {
            toggleMobileNav(false);
        }
    });

    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") toggleMobileNav(false);
    });
}

function selectPlan(planName) {
    if (planName === "Starter") {
        if (currentUser) {
            showToast("🚀 You're all set! Try the demo above.");
            scrollToPrompt();
        } else {
            openAuthModal("signup");
        }
        return;
    }

    joinEarlyAccess(planName);
}

async function copyToClipboard(text) {
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
            return true;
        }
    } catch {
        // The mail link remains available.
    }
    return false;
}

async function joinEarlyAccess(planName) {
    const label = planName && planName !== "Early Access"
        ? planName
        : "Early Access / Beta Program";

    const copied = await copyToClipboard(CONTACT_EMAIL);
    showToast(
        copied
            ? `📧 Opening your email app… (${CONTACT_EMAIL} is also copied)`
            : `📧 Opening your email app… If nothing opens, write to ${CONTACT_EMAIL}`
    );

    window.location.href =
        `mailto:${CONTACT_EMAIL}?subject=${encodeURIComponent(`Inklur ${label}`)}`;
}

function initMailtoLinks() {
    document.addEventListener("click", async (event) => {
        if (!(event.target instanceof Element)) return;

        const link = event.target.closest('a[href^="mailto:"]');
        if (!link) return;

        const address = (link.getAttribute("href") || "")
            .replace(/^mailto:/i, "")
            .split("?")[0] || CONTACT_EMAIL;

        const copied = await copyToClipboard(address);
        showToast(
            copied
                ? `📧 Opening your email app… (${address} is also copied)`
                : `📧 Opening your email app… If nothing opens, write to ${address}`
        );
    });
}

/* ==========================================
   USE CASE TABS
========================================== */

const useCaseData = {
    email: '"Summarize my important emails and prepare replies for my approval."',
    research: '"Find the top 5 competitors in the AI agent space and create a comparison table."',
    data: '"Extract all invoice amounts from these attached PDFs and put them into a Google Sheet."',
    automation: '"When someone fills out my website form, add them to Mailchimp and send a welcome email."'
};

const useCaseTitles = {
    email: "Email Automation",
    research: "Deep Research",
    data: "Data Extraction",
    automation: "Workflow Automation"
};

function showUseCase(type, button) {
    const box = document.getElementById("usecase-box");
    if (!box || !useCaseTitles[type]) return;

    document.querySelectorAll(".tab-btn").forEach((tab) => {
        tab.classList.remove("active");
        tab.setAttribute("aria-pressed", "false");
    });

    if (button) {
        button.classList.add("active");
        button.setAttribute("aria-pressed", "true");
    }

    box.innerHTML =
        `<h3>${escapeHTML(useCaseTitles[type])}</h3>` +
        `<p>${escapeHTML(useCaseData[type])}</p>`;
}

/* ==========================================
   PROMPT TEXTAREA
========================================== */

function initAutoResizeTextarea() {
    const input = document.getElementById("userInput");
    if (!input) return;

    input.addEventListener("input", autoResizeInput);
    autoResizeInput();
}

function autoResizeInput() {
    const input = document.getElementById("userInput");
    if (!input) return;

    input.style.height = "auto";
    input.style.height = `${input.scrollHeight}px`;
    input.style.overflowY = "hidden";
    input.classList.remove("overflow-active");
}

function handleEnter(event) {
    if (
        event.key === "Enter" &&
        !event.shiftKey &&
        !event.isComposing
    ) {
        event.preventDefault();
        sendPrompt();
    }
}

function handleEmailEnter(event) {
    if (
        event.key === "Enter" &&
        !event.shiftKey &&
        !event.isComposing
    ) {
        event.preventDefault();
        sendEmailPrompt();
    }
}

/* ==========================================
   EMAIL NOTIFICATION & TWO-STEP APPROVAL
========================================== */

let incomingEmails = [];
let dismissedIncomingEmailIds = new Set();

function startEmailPolling() {
    if (!currentUser || emailPollTimer) return;

    checkForIncomingEmails();
    emailPollTimer = setInterval(
        checkForIncomingEmails,
        EMAIL_POLL_INTERVAL_MS
    );
}

function stopEmailPolling() {
    if (!emailPollTimer) return;
    clearInterval(emailPollTimer);
    emailPollTimer = null;
}

document.addEventListener("visibilitychange", () => {
    if (!document.hidden && currentUser) checkForIncomingEmails();
});

function findIncomingEmail(emailId) {
    return incomingEmails.find(
        item => item.emailId === String(emailId || "")
    ) || null;
}

function normalizeIncomingEmail(data) {
    if (!data || typeof data !== "object") return null;

    const emailId = String(data.email_id || data.id || "").trim();
    if (!emailId) return null;

    const snippet = String(data.snippet || "");
    const notificationText = String(data.notification_text || "");

    return {
        emailId,
        sender: String(data.sender || ""),
        email: String(data.email || ""),
        subject: String(data.subject || "No Subject"),
        notificationText: [notificationText, snippet].filter(Boolean).join("\n\n"),
        classification: String(data.classification || "personal_or_work"),
        replyRequired: data.reply_required !== false,
        snippet,
        proposedReply: "",
        status: "pending"
    };
}

async function checkForIncomingEmails() {
    if (!currentUser || isCheckingEmail || document.hidden) return;

    isCheckingEmail = true;

    try {
        const result = await postJSON("/api/check-email-notifications", {});
        if (!result.success) return;

        const items = Array.isArray(result.items)
            ? result.items
            : (result.data ? [result.data] : []);

        let changed = false;

        for (const raw of items) {
            const incoming = normalizeIncomingEmail(raw);
            if (!incoming) continue;

            const existing = findIncomingEmail(incoming.emailId);
            if (existing) {
                existing.sender = incoming.sender || existing.sender;
                existing.email = incoming.email || existing.email;
                existing.subject = incoming.subject || existing.subject;
                existing.notificationText =
                    incoming.notificationText || existing.notificationText;
                existing.snippet = incoming.snippet || existing.snippet;
                existing.classification =
                    incoming.classification || existing.classification;
                existing.replyRequired = incoming.replyRequired;
            } else {
                incomingEmails.push(incoming);
                changed = true;
            }
        }

        // Notifications have their own container; open drafts remain untouched.
        if (changed || items.length) {
            renderEmailNotificationCard();
        }
    } catch (error) {
        if (error.status === 401) stopEmailPolling();
    } finally {
        isCheckingEmail = false;
    }
}


function setAutomationMode(mode) {
    const showEmail = mode === "email";

    const browserWorkspace = document.getElementById(
        "browserAutomationWorkspace"
    );
    const emailWorkspace = document.getElementById(
        "emailAutomationWorkspace"
    );
    const browserTab = document.getElementById("browserAutomationTab");
    const emailTab = document.getElementById("emailAutomationTab");

    if (!browserWorkspace || !emailWorkspace || !browserTab || !emailTab) {
        console.error("Automation workspace elements are missing.");
        return;
    }

    browserWorkspace.style.display = showEmail ? "none" : "block";
    emailWorkspace.style.display = showEmail ? "block" : "none";

    browserTab.classList.toggle("active", !showEmail);
    emailTab.classList.toggle("active", showEmail);

    browserTab.setAttribute("aria-selected", String(!showEmail));
    emailTab.setAttribute("aria-selected", String(showEmail));

    if (showEmail) {
        renderEmailNotificationCard();

        if (currentUser) {
            checkForIncomingEmails();
        }
    }
}

function updateEmailStatusVisibility() {
    const root = document.getElementById("emailStatus");
    const notifications = document.getElementById("emailNotifications");
    const active = document.getElementById("activeEmailCard");

    if (!root || !notifications || !active) return;

    root.style.display =
        notifications.innerHTML.trim() || active.innerHTML.trim()
            ? "block"
            : "none";
}

function clearActiveEmailCard() {
    const active = document.getElementById("activeEmailCard");
    if (active) active.innerHTML = "";
    updateEmailStatusVisibility();
}

function clearEmailWorkspace() {
    const notifications = document.getElementById("emailNotifications");
    const active = document.getElementById("activeEmailCard");

    if (notifications) notifications.innerHTML = "";
    if (active) active.innerHTML = "";

    updateEmailStatusVisibility();
}

function bindEmailCardActions(container) {
    const root = container || document.getElementById("emailNotifications");
    if (!root) return;

    root.querySelectorAll("[data-email-action]").forEach(button => {
        button.addEventListener("click", () => {
            const action = button.getAttribute("data-email-action");
            const emailId = button.getAttribute("data-email-id");

            if (action === "view") viewIncomingEmail(emailId);
            if (action === "cancel") dismissEmailCard(emailId);
            if (action === "back") returnToEmailInbox();
        });
    });
}

function renderEmailNotificationCard() {
    const notifications = document.getElementById("emailNotifications");
    if (!notifications) return;

    const visible = incomingEmails.filter(
        email => email.status === "pending" &&
            !dismissedIncomingEmailIds.has(email.emailId)
    );

    if (!visible.length) {
        notifications.innerHTML = "";
        updateEmailStatusVisibility();
        return;
    }

    notifications.innerHTML = `
        <details id="incomingEmailNotifications" class="email-notification-panel">
            <summary class="email-notification-summary">
                <span class="email-notification-title">Inbox notifications</span>
                <span class="email-notification-count">${visible.length}</span>
                <span class="email-notification-hint">View new messages</span>
            </summary>
            <div class="email-notification-list">
                ${visible.map(email => {
                    const label = email.classification === "service"
                        ? "Service alert"
                        : email.classification === "security"
                            ? "Security alert"
                            : "Personal / Work";

                    return `
                        <div class="email-notification-item">
                            <div class="email-notification-heading">
                                <strong>${escapeHTML(label)}</strong>
                                <span>New email</span>
                            </div>
                            <p class="email-notification-sender">
                                <strong>From:</strong>
                                ${escapeHTML(email.sender || "Unknown sender")}
                            </p>
                            <p class="email-notification-address">
                                <strong>Email:</strong>
                                ${escapeHTML(email.email || "Not available")}
                            </p>
                            <p class="email-notification-subject">
                                <strong>Subject:</strong>
                                ${escapeHTML(email.subject || "No subject")}
                            </p>
                            <p class="email-notification-message">
                                ${escapeHTML(email.notificationText || "")}
                            </p>
                            <div class="email-notification-actions">
                                <button type="button"
                                        class="email-notification-cancel"
                                        data-email-action="cancel"
                                        data-email-id="${escapeHTML(email.emailId)}">
                                    Cancel
                                </button>
                                <button type="button"
                                        class="email-notification-view"
                                        data-email-action="view"
                                        data-email-id="${escapeHTML(email.emailId)}">
                                    View
                                </button>
                            </div>
                        </div>
                    `;
                }).join("")}
            </div>
        </details>
    `;

    bindEmailCardActions(notifications);
    updateEmailStatusVisibility();
}

async function viewIncomingEmail(emailId) {
    const email = findIncomingEmail(emailId);
    if (!email || email.status !== "pending") return;

    setAutomationMode("email");
    pendingIncomingEmail = email;
    await prepareEmailReply(email.emailId);
}

function renderEmailLoadingCard() {
    const status = document.getElementById("activeEmailCard");
    if (!status || !pendingIncomingEmail) return;

    status.style.display = "block";
    status.innerHTML = `
        <div id="incomingEmailCard"
             style="margin-top:15px;padding:18px;border:1px solid #3b82f6;border-radius:12px;background:#0f172a;text-align:left;">
            <p style="color:#93c5fd;" role="status" aria-live="polite">
                Checking your email, Inklur is preparing the message details...
            </p>
        </div>
    `;
    updateEmailStatusVisibility();
}

async function prepareEmailReply(emailId) {
    const email = findIncomingEmail(emailId) || pendingIncomingEmail;
    if (!email?.emailId || email.status !== "pending") return;

    pendingIncomingEmail = email;
    email.status = "preparing";
    renderEmailLoadingCard();

    try {
        const result = await postJSON("/api/prepare-email-reply", {
            email_id: email.emailId
        });

        if (!result.success) {
            throw new Error(result.message || "Could not prepare the email.");
        }

        const data = result.data || result;

        if (result.reply_required === false || data.reply_required === false) {
            email.notificationText = String(
                data.notification_text || result.notification_text || ""
            );
            email.status = "notice";
            renderEmailNoticeCard();
            return;
        }

        email.email = String(data.to_email || email.email || "");
        email.sender = email.sender || email.email;
        email.subject = String(data.subject || email.subject || "No subject");
        email.proposedReply = String(
            data.proposed_reply || data.draft || ""
        );
        email.status = "drafted";
        renderEmailDraftCard();
    } catch (error) {
        email.status = "pending";
        pendingIncomingEmail = null;
        clearActiveEmailCard();
        renderEmailNotificationCard();
        if (typeof showToast === "function") showToast(error.message);
    }
}

function renderEmailNoticeCard() {
    const status = document.getElementById("activeEmailCard");
    const email = pendingIncomingEmail;
    if (!status || !email) return;

    status.style.display = "block";
    status.innerHTML = `
        <div id="incomingEmailCard"
             style="margin-top:15px;padding:18px;border:1px solid #64748b;border-radius:12px;background:#0f172a;text-align:left;">
            <div style="color:#93c5fd;font-weight:700;margin-bottom:12px;">
                Security / Service Notice
            </div>
            <p style="color:#f8fafc;margin:5px 0;">
                <strong>From:</strong> ${escapeHTML(email.sender)}
            </p>
            <p style="color:#cbd5e1;margin:5px 0;">
                <strong>Email:</strong> ${escapeHTML(email.email)}
            </p>
            <p style="color:#38bdf8;margin:8px 0;">
                <strong>Subject:</strong> ${escapeHTML(email.subject)}
            </p>
            <p style="color:#e2e8f0;margin:12px 0;">
                ${escapeHTML(email.notificationText)}
            </p>
            <p style="color:#94a3b8;font-size:.85rem;">
                Inklur has identified this as an automated notification.
            </p>
            <div style="display:flex;justify-content:flex-end;margin-top:12px;">
                <button type="button" data-email-action="back"
                    style="background:#475569;color:white;border:0;padding:8px 16px;border-radius:6px;cursor:pointer;">
                    Back to inbox
                </button>
            </div>
        </div>
    `;

    bindEmailCardActions(status);
    updateEmailStatusVisibility();
}

function renderEmailDraftCard() {
    const status = document.getElementById("activeEmailCard");
    const email = pendingIncomingEmail;
    if (!status || !email) return;

    status.style.display = "block";
    status.innerHTML = `
        <div class="action-card" id="incomingEmailCard"
             style="margin-top:15px;padding:18px;border:1px solid #3b82f6;border-radius:12px;background:#0f172a;text-align:left;">
            <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:12px;border-bottom:1px solid #1e293b;padding-bottom:8px;">
                <span style="background:#1e1b4b;color:#818cf8;padding:4px 10px;border-radius:20px;font-size:.8rem;font-weight:600;">
                    Reply Draft
                </span>
                <span style="color:#fbbf24;font-size:.8rem;font-weight:600;">
                    Review and edit before sending
                </span>
            </div>
            <p style="margin:4px 0;font-size:.9rem;color:#f8fafc;">
                <strong>To:</strong> ${escapeHTML(email.email || email.sender)}
            </p>
            <p style="margin:4px 0 10px;font-size:.9rem;color:#38bdf8;">
                <strong>Subject:</strong> ${escapeHTML(email.subject)}
            </p>
            <label for="autoEmailReplyText"
                   style="display:block;color:#fbbf24;font-size:.85rem;font-weight:600;margin-bottom:5px;">
                Proposed reply
            </label>
            <textarea id="autoEmailReplyText" maxlength="10000"
                      style="width:100%;min-height:120px;background:#0f172a;color:#f8fafc;border:1px solid #475569;border-radius:6px;padding:10px;font:inherit;resize:vertical;">${escapeHTML(email.proposedReply)}</textarea>
            <div id="emailCardActions" style="display:flex;gap:10px;justify-content:flex-end;flex-wrap:wrap;margin-top:12px;">
                <button type="button" data-email-action="back"
                        style="background:#475569;color:white;border:0;padding:8px 16px;border-radius:6px;font-weight:600;cursor:pointer;">
                    Back to inbox
                </button>
                <button type="button" id="approveAndSendEmailButton"
                        style="background:#16a34a;color:white;border:0;padding:8px 18px;border-radius:6px;font-weight:600;cursor:pointer;">
                    Approve &amp; Send Reply
                </button>
            </div>
        </div>
    `;

    bindEmailCardActions(status);

    const sendButton = status.querySelector("#approveAndSendEmailButton");
    if (sendButton) {
        sendButton.addEventListener("click", approveAndSendEmail);
    }
    updateEmailStatusVisibility();
}

function returnToEmailInbox() {
    if (pendingIncomingEmail &&
        ["drafted", "notice", "preparing"].includes(pendingIncomingEmail.status)) {
        pendingIncomingEmail.status = "pending";
    }

    pendingIncomingEmail = null;
    clearActiveEmailCard();
    renderEmailNotificationCard();
}

function removeEmailCard() {
    pendingIncomingEmail = null;
    clearActiveEmailCard();
    renderEmailNotificationCard();
}

function showEmailCardError(error) {
    const message = String(
        error && error.message
            ? error.message
            : "Something went wrong. Please try again."
    );

    if (typeof showToast === "function") showToast(message);

    const actions = document.getElementById("emailCardActions");
    if (actions) {
        const notice = document.createElement("p");
        notice.setAttribute("role", "alert");
        notice.style.cssText = "width:100%;color:#fca5a5;font-size:.85rem;";
        notice.textContent = message;
        actions.prepend(notice);
    }
}

async function dismissEmailCard(emailId) {
    const id = String(
        emailId || pendingIncomingEmail?.emailId || ""
    );

    if (!id) {
        removeEmailCard();
        return;
    }

    try {
        const result = await postJSON(
            "/api/dismiss-email-notification",
            { email_id: id }
        );

        if (!result.success) {
            throw new Error(
                result.message || "Email notification could not be dismissed."
            );
        }

        dismissedIncomingEmailIds.add(id);

        const email = findIncomingEmail(id);
        if (email) email.status = "ignored";

        if (pendingIncomingEmail?.emailId === id) {
            pendingIncomingEmail = null;
            clearActiveEmailCard();
        }

        renderEmailNotificationCard();
    } catch (error) {
        console.error("Email dismissal failed:", error);
        showToast(
            error.message || "Could not dismiss this email notification."
        );
    }
}

async function approveAndSendEmail() {
    const email = pendingIncomingEmail;
    const box = document.getElementById("autoEmailReplyText");
    const actions = document.getElementById("emailCardActions");

    if (!email?.emailId || !box || isSendingEmail) return;

    const body = box.value.trim();
    const toEmail = String(email.email || "").trim();
    const subject = String(email.subject || "No Subject").trim().slice(0, 200);

    if (!body) {
        showToast("Please add a reply before sending.");
        box.focus();
        return;
    }

    isSendingEmail = true;
    if (actions) {
        actions.innerHTML =
            '<span role="status" aria-live="polite" style="color:#93c5fd;">Requesting approval...</span>';
    }

    try {
        const content = {
            email_id: email.emailId,
            to_email: toEmail,
            subject: subject || "No Subject",
            body
        };

        // Keep the existing explicit approval and exact-content send flow.
        const approval = await postJSON("/api/approve-email-send", content);
        if (!approval.success || !approval.approval_id) {
            throw new Error(
                approval.message || "Email approval could not be created."
            );
        }

        if (actions) {
            actions.innerHTML =
                '<span role="status" aria-live="polite" style="color:#93c5fd;">Sending approved reply...</span>';
        }

        const result = await postJSON("/api/send-email", {
            ...content,
            approval_id: approval.approval_id,
            idempotency_key: newIdempotencyKey()
        });

        if (result.status !== "success" && !result.success) {
            throw new Error(
                result.message || result.error || "Reply was not sent."
            );
        }

        email.status = "sent";
        pendingIncomingEmail = null;
        clearActiveEmailCard();

        if (typeof showToast === "function") {
            showToast("? Reply sent successfully.");
        }

        renderEmailNotificationCard();
    } catch (error) {
        showEmailCardError(error);
    } finally {
        isSendingEmail = false;
    }
}


async function sendPrompt() {
    if (!currentUser) {
        openAuthModal("login");
        return;
    }
    if (isExecuting) return;

    const input = document.getElementById("userInput");
    const status = document.getElementById("demoStatus");
    const executeButton = document.querySelector(".send-btn");
    if (!input || !status) return;
    if (!executeButton) return;

    const text = input.value.trim();
    status.style.display = "block";

    if (!text) {
        status.innerHTML =
            '<div class="glass-card" role="alert">⚠️ Please enter a prompt for Inklur.</div>';
        input.focus();
        return;
    }

    status.innerHTML =
        '<div class="glass-card" role="status" aria-live="polite">⏳ Inklur is analyzing your task…</div>';
    isExecuting = true;
    executeButton.disabled = true;
    executeButton.textContent = "⏳ Working…";

    try {
        const result = await postJSON(
            "/api/execute",
            {
                prompt: text,
                automation_mode: "browser",
                history: chatHistory.slice(-20)
            },
            240_000
        );

        if (!result.success) {
            throw new Error(result.message || result.error || "Request failed.");
        }

        selectedContactEmail = null;

        const historyText =
            result.result ||
            result.message ||
            result.parsed_action?.message ||
            "Task analyzed.";

        chatHistory.push({ sender: "user", text });
        chatHistory.push({
            sender: "model",
            text: typeof historyText === "string"
                ? historyText
                : JSON.stringify(historyText)
        });

        chatHistory = chatHistory.slice(-MAX_HISTORY_ITEMS);
        safeSave("inklur_history", chatHistory);
        renderHistoryList();
        displayAIResponse(result, status);

        input.value = "";
        input.style.height = "auto";
        input.classList.remove("overflow-active");
    } catch (error) {
        status.innerHTML =
            `<div class="glass-card" role="alert">❌ ${escapeHTML(friendlyNetworkError(error))}</div>`;
    } finally {
        isExecuting = false;
        executeButton.disabled = false;
        executeButton.textContent = "Execute 🚀";
    }
}


async function sendEmailPrompt(
    confirmedUnlistedRecipient = false,
    manualRecipientEmail = ""
) {
    if (!currentUser) {
        openAuthModal("login");
        return;
    }
    if (isExecuting) return;

    const input = document.getElementById("emailUserInput");
    const status = document.getElementById("emailExecutionStatus");
    const button = document.getElementById("emailSendButton");

    if (!input || !status || !button) return;

    const text = input.value.trim();

    if (!text) {
        status.innerHTML =
            '<div class="glass-card" role="alert">Please describe your Gmail task.</div>';
        input.focus();
        return;
    }

    pendingEmailPrompt = text;
    if (manualRecipientEmail) {
        pendingManualRecipientEmail = manualRecipientEmail.trim();
    }

    status.innerHTML =
        '<div class="glass-card" role="status">Inklur is analyzing your Gmail task...</div>';

    isExecuting = true;
    button.disabled = true;
    button.textContent = "Working...";

    try {
        const payload = {
            prompt: text,
            automation_mode: "email"
        };

        if (confirmedUnlistedRecipient) {
            payload.confirm_unlisted_recipient = true;
        }

        if (selectedContactEmail) {
            payload.selected_contact_email = selectedContactEmail;
        }

        if (pendingManualRecipientEmail) {
            payload.manual_recipient_email = pendingManualRecipientEmail;
        }

        const result = await postJSON("/api/execute", payload, 60000);

        if (!result.success) {
            throw new Error(result.message || result.error || "Gmail request failed.");
        }

        if (result.tool_name !== "gmail_automation") {
            throw new Error("The request was not recognized as a Gmail task.");
        }

        if ((result.result || {}).status !== "recipient_confirmation_required") {
            selectedContactEmail = null;
        }
        displayGmailResponse(result.result || {}, status);

        const gmailResult = result.result || {};

        if (gmailResult.status === "success") {
            pendingEmailPrompt = "";
            pendingManualRecipientEmail = "";
            input.value = "";
            input.style.height = "auto";
        }

    } catch (error) {
        status.innerHTML =
            `<div class="glass-card" role="alert">${escapeHTML(friendlyNetworkError(error))}</div>`;
    } finally {
        isExecuting = false;
        button.disabled = false;
        button.textContent = "Run Email Task";
    }
}


async function confirmUnlistedRecipient() {
    const input = document.getElementById("emailUserInput");
    if (input && pendingEmailPrompt) {
        input.value = pendingEmailPrompt;
    }
    await sendEmailPrompt(true);
}

function declineUnlistedRecipient() {
    pendingEmailPrompt = "";
    pendingManualRecipientEmail = "";
    const status = document.getElementById("emailExecutionStatus");
    if (status) {
        status.innerHTML =
            '<div class="glass-card" role="status">Draft creation cancelled. No email was sent.</div>';
    }
}


function displayAIResponse(data, status) {
    if (!status || !data) return;

    if (data.tool_name === "gmail_automation") {
        displayGmailResponse(data.result || {}, status);
        return;
    }

    const raw = data.result ??
        data.parsed_action?.message ??
        "Task analyzed successfully.";

    const text = typeof raw === "string" ? raw : JSON.stringify(raw, null, 2);

    let html = `
        <div>
            🚀 <strong>Inklur Response:</strong>
            <div class="glass-card" style="margin-top:6px;white-space:pre-wrap;">
                ${escapeHTML(text)}
            </div>
        </div>
    `;

    if (data.action_required && data.parsed_action) {
        currentPendingAction = data.parsed_action;
        currentTaskId = data.task_id || null;
        persistCurrentTaskId();
        stopTaskProgressPolling();

        currentApprovalId =
            data.approval_id ||
            data.parsed_action.approval_id ||
            null;

        const action = data.parsed_action;
        const parameters = Array.isArray(action.parameters)
            ? action.parameters
            : [];

        const displayParameters = parameters.filter((param) =>
            !/^(url|website|site)$/i.test(
                String(param.label || "").trim()
            )
        );

        const parametersHTML = displayParameters.map((param) => `
            <div style="display:flex;justify-content:space-between;gap:12px;margin-bottom:4px;font-size:.85rem;">
                <span style="color:#94a3b8;">${escapeHTML(param.label)}:</span>
                <span style="color:#f1f5f9;text-align:right;overflow-wrap:anywhere;">
                    ${escapeHTML(param.value)}
                </span>
            </div>
        `).join("");

        const selectedWebsiteMessage =
            typeof action.message === "string" ? action.message : "";

        const selectedWebsiteTitleMatch = selectedWebsiteMessage.match(
            /^Selected website:\s*(.*?)\.\s*Review the website and browser actions before execution\.?$/i
        );

        const selectedWebsiteTitle = selectedWebsiteTitleMatch
            ? selectedWebsiteTitleMatch[1]
            : selectedWebsiteMessage;

        const selectedWebsiteParams = parameters.filter((param) =>
            /url|website|site/i.test(String(param.label || ""))
        );

        const selectedWebsiteHTML =
            selectedWebsiteTitle || selectedWebsiteParams.length
                ? `
                    <div style="background:#172554;border:1px solid #3b82f6;padding:10px;border-radius:6px;margin-bottom:12px;">
                        <div style="color:#93c5fd;font-size:.8rem;font-weight:700;margin-bottom:6px;">
                            Selected website
                        </div>
                        ${selectedWebsiteTitle
                            ? `<div style="color:#f8fafc;font-weight:600;margin-bottom:6px;">${escapeHTML(selectedWebsiteTitle)}</div>`
                            : ""}
                        ${selectedWebsiteParams.map((param) => `
                            <div style="font-size:.85rem;color:#bfdbfe;overflow-wrap:anywhere;">
                                ${escapeHTML(String(param.label || "Website URL"))}:
                                ${escapeHTML(String(param.value ?? ""))}
                            </div>
                        `).join("")}
                    </div>
                `
                : "";

        html += `
            <div class="action-card" id="activeActionCard"
                 style="margin-top:15px;padding:16px;border:1px solid #3b82f6;border-radius:10px;background:#0f172a;text-align:left;">
                <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
                    <span style="color:#818cf8;font-size:.8rem;font-weight:600;">
                        ⚡ ${escapeHTML(action.tool_name || "System Automation")}
                    </span>
                    <span id="cardStatusBadge" style="color:#fbbf24;font-size:.8rem;font-weight:600;">
                        Pending approval
                    </span>
                </div>
                <h3 style="margin:0 0 10px;color:#f8fafc;font-size:.95rem;">
                    ${escapeHTML(action.action_title || "Task Execution Plan")}
                </h3>
                ${selectedWebsiteHTML}
                <div style="background:#1e293b;padding:10px;border-radius:6px;margin-bottom:12px;">
                    ${parametersHTML}
                </div>
                <div id="taskProgressMessage"
                     role="status" aria-live="polite"
                     style="font-size:.82rem;color:#93c5fd;margin:8px 0;">
                    Waiting for your approval.
                </div>
                <div id="cardActionsGroup" style="display:flex;gap:10px;justify-content:flex-end;flex-wrap:wrap;">
                    <button type="button" onclick="cancelAction()"
                            style="background:#475569;color:white;border:0;padding:8px 14px;border-radius:6px;font-weight:600;cursor:pointer;">
                        Cancel
                    </button>
                    <button type="button" onclick="approveAction()"
                            ${currentApprovalId ? "" : "disabled"}
                            style="background:#16a34a;color:white;border:0;padding:8px 14px;border-radius:6px;font-weight:600;cursor:pointer;">
                        Approve &amp; Execute
                    </button>
                </div>
                ${currentApprovalId ? "" : '<p role="alert" style="margin-top:10px;color:#fca5a5;font-size:.85rem;">The server did not provide a verifiable approval. Please run the task again.</p>'}
            </div>
        `;
    }

    status.innerHTML = html;
}

function manualRecipientFormHTML() {
    return `
        <div class="email-manual-recipient">
            <label for="manualRecipientEmail">
                Or enter the recipient's email address manually
            </label>
            <input id="manualRecipientEmail"
                   class="email-manual-recipient-input"
                   type="email"
                   placeholder="name@example.com"
                   autocomplete="email">
            <button type="button"
                    class="email-manual-recipient-button"
                    onclick="submitManualRecipient()">
                Continue with this email
            </button>
        </div>
    `;
}

async function submitManualRecipient() {
    const field = document.getElementById("manualRecipientEmail");
    const status = document.getElementById("emailExecutionStatus");
    const email = String(field?.value || "").trim();

    if (!/^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$/.test(email)) {
        if (status) {
            status.insertAdjacentHTML(
                "beforeend",
                '<p role="alert" style="color:#f87171;">Please enter a valid email address.</p>'
            );
        }
        field?.focus();
        return;
    }

    if (!pendingEmailPrompt) {
        if (status) {
            status.innerHTML =
                '<div class="glass-card" role="alert">Please enter your email task again.</div>';
        }
        return;
    }

    selectedContactEmail = null;
    pendingManualRecipientEmail = email.toLowerCase();

    const promptInput = document.getElementById("emailUserInput");
    if (promptInput) promptInput.value = pendingEmailPrompt;

    await sendEmailPrompt(false, pendingManualRecipientEmail);
}

function displayGmailResponse(result, status) {
    if (result.status === "manual_recipient_required") {
        status.innerHTML = `
            <div class="glass-card" role="status" style="margin-top:10px;border-color:#fbbf24;">
                <p style="margin:0 0 8px;color:#f8fafc;">
                    ${escapeHTML(result.message || "No saved contact was found.")}
                </p>
                ${manualRecipientFormHTML()}
            </div>
        `;
        return;
    }

    if (result.status === "recipient_confirmation_required") {
        const recipient = String(result.target_email || "");
        status.innerHTML = `
            <div class="glass-card" role="status" style="margin-top:10px;border-color:#fbbf24;">
                <p style="margin:0 0 12px;color:#f8fafc;">
                    ${escapeHTML(result.message || "This address is not in your saved contacts.")}
                </p>
                <p style="margin:0 0 12px;overflow-wrap:anywhere;">
                    <strong>Recipient:</strong> ${escapeHTML(recipient)}
                </p>
                <button type="button" onclick="confirmUnlistedRecipient()"
                        style="background:#2563eb;color:white;border:0;padding:9px 14px;border-radius:6px;cursor:pointer;">
                    Yes, prepare draft
                </button>
                <button type="button" onclick="declineUnlistedRecipient()"
                        style="margin-left:8px;background:#475569;color:white;border:0;padding:9px 14px;border-radius:6px;cursor:pointer;">
                    No
                </button>
            </div>
        `;
        return;
    }

    if (result.status === "multiple_found" && Array.isArray(result.contacts)) {
        currentContacts = result.contacts;

        status.innerHTML = `
            <div class="glass-card" style="margin-top:10px;border-color:#fbbf24;">
                <h3 style="margin:0 0 12px;color:#fbbf24;font-size:1rem;">
                    Matching contacts found
                </h3>
                <p style="margin-bottom:12px;font-size:.9rem;color:#cbd5e1;">
                    ${escapeHTML(result.message || "Choose the correct contact.")}
                </p>
                <label for="contactSearchInput"
                       style="display:block;margin-bottom:6px;color:#f8fafc;font-size:.85rem;">
                    Search by name, email, organization or phone
                </label>
                <input id="contactSearchInput" type="search"
                       placeholder="Type a name or email address..."
                       oninput="renderContactOptions(this.value)"
                       autocomplete="off"
                       style="width:100%;box-sizing:border-box;background:#0f172a;color:#f8fafc;border:1px solid #475569;border-radius:6px;padding:10px;font:inherit;margin-bottom:10px;">
                <p id="contactSearchCount"
                   style="font-size:.8rem;color:#94a3b8;margin:0 0 8px;"></p>
                <div id="contactOptions"
                     style="max-height:300px;overflow-y:auto;"></div>
                <button type="button" onclick="cancelContactSelection()"
                        style="margin-top:10px;background:#475569;color:white;border:0;padding:9px 14px;border-radius:6px;cursor:pointer;">
                    Cancel
                </button>
                ${manualRecipientFormHTML()}
            </div>
        `;

        renderContactOptions("");
        return;
    }

    if (result.status === "read_success") {
        const sender = String(result.sender_name || "");
        const senderEmail = String(result.sender_email || "");
        const subject = String(result.subject || "No subject");
        const date = String(result.date || "");
        const body = String(result.body || result.snippet || "No readable message content.");

        status.innerHTML = `
            <div class="glass-card" role="status"
                 style="margin-top:10px;text-align:left;border-color:#16a34a;">
                <h3 style="margin:0 0 10px;color:#4ade80;font-size:1rem;">
                    Email found ? Read only
                </h3>
                <p style="margin:5px 0;overflow-wrap:anywhere;">
                    <strong>From:</strong> ${escapeHTML(sender)}
                    ${senderEmail ? `(${escapeHTML(senderEmail)})` : ""}
                </p>
                <p style="margin:5px 0;overflow-wrap:anywhere;">
                    <strong>Subject:</strong> ${escapeHTML(subject)}
                </p>
                ${date ? `<p style="margin:5px 0;"><strong>Date:</strong> ${escapeHTML(date)}</p>` : ""}
                <div style="margin-top:12px;padding:12px;background:#0f172a;border-radius:6px;white-space:pre-wrap;overflow-wrap:anywhere;">${escapeHTML(body)}</div>
                <p style="margin:10px 0 0;color:#86efac;font-size:.8rem;">
                    This email was only read. No draft was created and nothing was sent.
                </p>
            </div>
        `;
        return;
    }

    if (result.status !== "success") {
        status.innerHTML =
            `<div class="glass-card" role="alert" style="color:#f87171;">Email task failed: ${escapeHTML(result.message || result.error || "Unknown error.")}</div>`;
        return;
    }

    const emailId = String(result.message_id || result.email_id || "");
    const originalSubject = String(result.subject || "No subject").trim();
    const reviewSubject = /^re:/i.test(originalSubject)
        ? originalSubject
        : `Re: ${originalSubject}`;

    pendingDirectEmail = {
        emailId,
        toEmail: String(result.target_email || ""),
        subject: emailId ? reviewSubject : originalSubject,
        isNewMessage: !emailId,
        idempotencyKey: newIdempotencyKey(),
        sendAttemptContent: null
    };

    status.innerHTML = `
        <div class="glass-card" style="margin-top:10px;text-align:left;border-color:#3b82f6;">
            <h3 style="margin:0 0 10px;color:#38bdf8;font-size:1rem;">
                Review email ${pendingDirectEmail.isNewMessage ? "message" : "reply"}
            </h3>
            <p style="margin:4px 0;font-size:.9rem;">
                <strong>To:</strong> ${escapeHTML(pendingDirectEmail.toEmail)}
            </p>
            <label for="emailSubject" style="display:block;color:#fbbf24;margin:10px 0 6px;font-size:.9rem;font-weight:600;">
                Subject
            </label>
            <input id="emailSubject" type="text" maxlength="200"
                   value="${escapeHTML(pendingDirectEmail.subject)}"
                   placeholder="Enter email subject"
                   style="width:100%;box-sizing:border-box;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:6px;padding:9px;font:inherit;">
            <label for="emailMessage" style="display:block;color:#fbbf24;margin:10px 0 6px;font-size:.9rem;font-weight:600;">
                ${pendingDirectEmail.isNewMessage ? "Write your message" : "Proposed reply (edit before sending)"}
            </label>
            <textarea id="emailMessage" maxlength="10000"
                      placeholder="Write your email message here..."
                      style="width:100%;min-height:110px;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:6px;padding:8px;font:inherit;resize:vertical;">${escapeHTML(result.proposed_reply || "")}</textarea>
            <button type="button" onclick="sendDirectEmail()"
                    style="margin-top:12px;width:100%;background:#2563eb;color:white;border:0;padding:10px;border-radius:6px;font-weight:bold;cursor:pointer;">
                Approve &amp; Send Email
            </button>
        </div>
    `;
}

function renderContactOptions(searchTerm) {
    const container = document.getElementById("contactOptions");
    const count = document.getElementById("contactSearchCount");
    if (!container) return;

    const query = String(searchTerm || "").trim().toLowerCase();

    const filtered = currentContacts
        .map((contact, index) => ({ contact, index }))
        .filter(({ contact }) => {
            const searchable = [
                contact.name,
                contact.email,
                contact.organization,
                contact.title,
                contact.phone
            ].map(value => String(value || "").toLowerCase());
            return !query || searchable.some(value => value.includes(query));
        });

    if (count) {
        count.textContent = `${filtered.length} of ${currentContacts.length} contacts`;
    }

    if (!filtered.length) {
        container.innerHTML =
            '<p style="color:#fbbf24;text-align:center;padding:12px;">No matching contacts found.</p>';
        return;
    }

    container.innerHTML = filtered.map(({ contact, index }) => `
        <div style="background:#1e293b;border:1px solid #334155;padding:10px;margin-bottom:8px;border-radius:8px;display:flex;justify-content:space-between;align-items:center;gap:10px;">
            <div style="min-width:0;">
                <div style="font-size:.8rem;color:#94a3b8;">Option ${index + 1}</div>
                <div style="font-weight:600;color:#f8fafc;overflow-wrap:anywhere;">
                    ${escapeHTML(contact.name || "Unknown")}
                </div>
                <div style="font-size:.8rem;color:#38bdf8;overflow-wrap:anywhere;">
                    ${escapeHTML(contact.email || "")}
                </div>
                ${contact.organization ? `<div style="font-size:.8rem;color:#cbd5e1;">Organization: ${escapeHTML(contact.organization)}</div>` : ""}
                ${contact.title ? `<div style="font-size:.8rem;color:#cbd5e1;">Designation: ${escapeHTML(contact.title)}</div>` : ""}
                ${contact.phone ? `<div style="font-size:.8rem;color:#cbd5e1;">Phone: ${escapeHTML(contact.phone)}</div>` : ""}
            </div>
            <button type="button" onclick="handleContactSelection(${index})"
                    style="background:#6366f1;color:white;border:0;padding:6px 14px;border-radius:6px;cursor:pointer;flex-shrink:0;">
                Select
            </button>
        </div>
    `).join("");
}

function cancelContactSelection() {
    currentContacts = [];
    selectedContactEmail = null;
    pendingEmailPrompt = "";
    pendingManualRecipientEmail = "";

    const status = document.getElementById("emailExecutionStatus");
    if (status) {
        status.innerHTML =
            '<div class="glass-card" role="status">Contact selection cancelled. No email draft was created or sent.</div>';
    }
}

function handleContactSelection(index) {
    const contact = currentContacts[index];

    if (!contact || !contact.email || !pendingEmailPrompt) return;

    selectedContactEmail = contact.email;

    const input = document.getElementById("emailUserInput");
    if (input) input.value = pendingEmailPrompt;

    sendEmailPrompt();
}

/* ==========================================
   APPROVE OR CANCEL A PLANNED ACTION
========================================== */

async function approveAction() {
    if (!currentApprovalId || !currentPendingAction || isExecuting) return;

    const badge = document.getElementById("cardStatusBadge");
    const actions = document.getElementById("cardActionsGroup");
    isExecuting = true;

    if (badge) badge.textContent = "Running…";
    if (actions) {
        actions.innerHTML =
            '<span role="status" aria-live="polite" style="color:#93c5fd;">Running approved task…</span>';
    }

    try {
        startTaskProgressPolling();
        const result = await postJSON(
            "/api/execute-task",
            { approval_id: currentApprovalId },
            120_000
        );

        if (!result.success) {
            throw new Error(result.message || result.error || "Execution failed.");
        }

        const data = result.data || result;

        // A page confirmation is useful evidence, but is not server-side verification.
        if (result.verification_status === "PageConfirmed") {
            if (badge) {
                badge.textContent = "Website confirmation";
                badge.style.color = "#fbbf24";
            }

            const screenshot = safeScreenshotDataURL(
                data.screenshot || result.screenshot || ""
            );
            const answer = String(data.answer || data.page_text || "").trim();
            const pageInfo =
                `Page: ${String(data.page_title || "Unknown")}\\n` +
                `URL: ${String(data.target_url || "Unknown")}`;

            if (actions) {
                actions.innerHTML = `
                    <div style="width:100%;margin-top:10px;">
                        <div style="color:#34d399;font-weight:600;margin-bottom:8px;">
                            Website confirmation detected
                        </div>
                        <p>${escapeHTML(String(result.message || data.message || "The website displayed a submission confirmation."))}</p>
                        <p style="color:#fbbf24;">
                            Independent server-side verification was not available.
                            Check the destination account or records if confirmation is critical.
                        </p>
                        <div style="padding:10px;margin-bottom:10px;border:1px solid #334155;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere;color:inherit;">${escapeHTML(pageInfo)}</div>
                        ${answer ? `<div style="padding:12px;margin-bottom:10px;border:1px solid #334155;border-radius:8px;white-space:pre-wrap;color:inherit;">${escapeHTML(answer)}</div>` : ""}
                        ${screenshot ? renderBrowserScreenshot(screenshot, "Page showing submission confirmation", "Submission confirmation", data.page_title || "", data.target_url || "") : ""}
                    </div>
                `;
            }

            currentPendingAction = null;
            currentApprovalId = null;
            return;
        }

        // Stage 2: show the final consequential DOM action for explicit approval.
        if (result.requires_dom_approval && result.dom_approval_id) {
            const screenshot = safeScreenshotDataURL(
                typeof result.screenshot === "string"
                    ? `data:image/jpeg;base64,${result.screenshot}`
                    : ""
            );

            if (!screenshot) {
                throw new Error(
                    "The final action screenshot is unavailable. Approval is blocked."
                );
            }

            currentApprovalId = result.dom_approval_id;
            currentTaskId = result.task_id || currentTaskId;
            persistCurrentTaskId();
            currentPendingAction = {
                stage: "dom_commit",
                tool_name: "web_automation"
            };

            if (badge) {
                badge.textContent = "Final review required";
                badge.style.color = "#fbbf24";
            }

            const pageInfo = [
                `Page: ${String(data.page_title || "Unknown")}`,
                `URL: ${String(data.target_url || "Unknown")}`
            ].join("\n");

            if (actions) {
                actions.innerHTML = `
                    <div style="width:100%;margin-top:10px;">
                        <div style="font-weight:600;color:#fbbf24;margin-bottom:8px;">
                            Review final action
                        </div>
                        <p>${escapeHTML(String(data.reason || "A consequential action is ready for approval."))}</p>
                        <p style="color:#fbbf24;">
                            Nothing has been committed yet. Approving will execute the action shown on this page.
                        </p>
                        <div style="padding:10px;margin-bottom:10px;border:1px solid #334155;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere;color:inherit;">${escapeHTML(pageInfo)}</div>
                        ${screenshot ? renderBrowserScreenshot(screenshot, "Page awaiting final action approval", "Approval preview") : ""}
                        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px;">
                            <button type="button" onclick="approveAction()" style="padding:10px 14px;border:0;border-radius:7px;background:#16a34a;color:white;cursor:pointer;">Approve final action</button>
                            <button type="button" onclick="cancelAction()" style="padding:10px 14px;border:1px solid #64748b;border-radius:7px;background:transparent;color:inherit;cursor:pointer;">Cancel</button>
                        </div>
                    </div>
                `;
            }

            return;
        }

        // Stage 1: show verified values and request separate submission approval.
        if (result.requires_submit_approval && result.submit_approval_id) {
            const preview = Array.isArray(data.form_preview) ? data.form_preview : [];
            const seenFields = new Set();

            const validPreview =
                preview.length >= 1 &&
                preview.length <= 10 &&
                preview.every(item => {
                    if (
                        !item ||
                        item.verified !== true ||
                        typeof item.field !== "string" ||
                        !item.field.trim() ||
                        !(typeof item.value === "string" || typeof item.value === "boolean") ||
                        seenFields.has(item.field)
                    ) {
                        return false;
                    }

                    seenFields.add(item.field);
                    return true;
                });

            if (!validPreview) {
                throw new Error("Form values could not be verified. Submission is blocked.");
            }

            currentApprovalId = result.submit_approval_id;
            currentPendingAction = {
                stage: result.submit_stage || "demoqa_submit",
                tool_name: "web_automation"
            };

            if (badge) {
                badge.textContent = "Review required";
                badge.style.color = "#fbbf24";
            }

            const previewHtml = preview.map(item => `
                <div style="padding:9px;margin:7px 0;border:1px solid #334155;border-radius:7px;">
                    <div style="font-size:12px;color:#94a3b8;margin-bottom:4px;">${escapeHTML(item.field)}</div>
                    <div style="white-space:pre-wrap;overflow-wrap:anywhere;">${escapeHTML(String(item.value))}</div>
                    <div style="font-size:12px;color:#34d399;margin-top:4px;">✓ Verified</div>
                </div>
            `).join("");

            const screenshot = safeScreenshotDataURL(result.screenshot || data.screenshot);

            if (actions) {
                actions.innerHTML = `
                    <div style="width:100%;margin-top:10px;">
                        <div style="font-weight:600;color:#fbbf24;margin-bottom:8px;">
                            Review before submitting
                        </div>
                        <p>These fields have been filled and verified. Nothing has been submitted yet.</p>
                        ${previewHtml}
                        ${screenshot ? renderBrowserScreenshot(screenshot, "Verified form preview", "Form preview") : ""}
                        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px;">
                            <button type="button" onclick="approveAction()" style="padding:10px 14px;border:0;border-radius:7px;background:#16a34a;color:white;cursor:pointer;">Approve &amp; Submit</button>
                            <button type="button" onclick="cancelAction()" style="padding:10px 14px;border:1px solid #64748b;border-radius:7px;background:transparent;color:inherit;cursor:pointer;">Cancel</button>
                        </div>
                    </div>
                `;
            }

            return;
        }

        if (badge) {
            badge.textContent = "Completed";
            badge.style.color = "#34d399";
        }

        const screenshot = safeScreenshotDataURL(result.screenshot || data.screenshot);
        const answer = String(data.answer || "").trim();
        const pageInfo = `Page: ${String(data.page_title || "Unknown")}\nURL: ${String(data.target_url || "Unknown")}`;

        if (actions && (screenshot || answer)) {
            actions.innerHTML = `
                <div style="width:100%;margin-top:10px;">
                    <div style="color:#34d399;font-weight:600;margin-bottom:8px;">
                        ✅ Browser result
                    </div>
                    <div style="padding:10px;margin-bottom:10px;border:1px solid #334155;border-radius:8px;white-space:pre-wrap;color:inherit;">${escapeHTML(pageInfo)}</div>
                    ${answer ? `<div style="padding:12px;margin-bottom:10px;border:1px solid #334155;border-radius:8px;white-space:pre-wrap;color:inherit;">${escapeHTML(answer)}</div>` : ""}
                    ${screenshot ? renderBrowserScreenshot(
                        screenshot,
                        "Screenshot of the approved browser task",
                        "Browser result",
                        data.page_title || "",
                        data.target_url || ""
                    ) : ""}
                </div>
            `;
        } else if (actions) {
            actions.innerHTML =
                '<span role="status" style="color:#34d399;font-weight:600;">✅ Task completed, but no page answer was returned.</span>';
        }

        currentPendingAction = null;
        currentApprovalId = null;
    } catch (error) {
        stopTaskProgressPolling();

        const unverifiedBrowserSubmit =
            currentPendingAction?.tool_name === "web_automation" &&
            error.status === 502 &&
            error.data?.verification_status === "Unverified";

        if (unverifiedBrowserSubmit) {
            if (badge) {
                badge.textContent = "Verification unavailable";
                badge.style.color = "#fbbf24";
            }

            if (actions) {
                actions.innerHTML =
                    `<span role="alert" style="color:#fbbf24;">The website may have received this submission, but Inklur could not independently verify it. Check the destination website or account before trying again.</span>`;
            }

            currentPendingAction = null;
            currentApprovalId = null;
        } else {
            if (badge) {
                badge.textContent = "Failed";
                badge.style.color = "#fda4af";
            }

            if (actions) {
                actions.innerHTML =
                    `<span role="alert" style="color:#f87171;">${escapeHTML(friendlyNetworkError(error))}</span>`;
            }
        }
    } finally {
        isExecuting = false;
    }
}

function safeScreenshotDataURL(value) {
    if (typeof value !== "string" || value.length > 8_000_000) return "";

    if (/^data:image\/(?:jpeg|png);base64,[A-Za-z0-9+/=_-]+$/.test(value)) {
        return value;
    }

    if (/^[A-Za-z0-9+/]+={0,2}$/.test(value) && value.length % 4 === 0) {
        return "data:image/jpeg;base64," + value;
    }

    return "";
}

async function cancelAction() {
    const approvalId = currentApprovalId;
    const badge = document.getElementById("cardStatusBadge");
    const actions = document.getElementById("cardActionsGroup");

    if (approvalId) {
        try {
            const result = await postJSON(
                "/api/cancel-action",
                { approval_id: approvalId }
            );

            if (!result || result.success !== true) {
                showToast("Cancellation could not be confirmed. Please try again.", 5000);
                return;
            }
        } catch (error) {
            showToast(friendlyNetworkError(error), 5000);
            return;
        }
    }

    if (badge) {
        badge.textContent = "Cancelled";
        badge.style.color = "#f87171";
    }

    if (actions) {
        actions.innerHTML =
            '<span role="status" style="color:#f87171;font-weight:600;">Task cancelled.</span>';
    }

    currentPendingAction = null;
    currentApprovalId = null;
    currentTaskId = null;
    persistCurrentTaskId();
    stopTaskProgressPolling();
}

/* ==========================================
   SEND A DIRECT EMAIL
========================================== */

async function sendDirectEmail() {
    const box = document.getElementById("emailMessage");
    if (!pendingDirectEmail || !box || isSendingEmail) return;

    const body = box.value.trim();
    if (!body) {
        showToast("Please write a message before sending.");
        box.focus();
        return;
    }

    const subjectBox = document.getElementById("emailSubject");
    const subject = String(
        subjectBox ? subjectBox.value : pendingDirectEmail.subject || ""
    ).trim().slice(0, 200);

    if (!subject) {
        showToast("Please enter an email subject.");
        if (subjectBox) subjectBox.focus();
        return;
    }

    isSendingEmail = true;
    const button = document.querySelector(
        "#emailExecutionStatus button[onclick='sendDirectEmail()']"
    );
    if (button) {
        button.disabled = true;
        button.textContent = "Requesting approval…";
    }

    try {
        const content = {
            email_id: pendingDirectEmail.emailId || null,
            to_email: String(pendingDirectEmail.toEmail || "").trim(),
            subject,
            body
        };

        const contentSnapshot = JSON.stringify(content);

        if (
            pendingDirectEmail.sendAttemptContent &&
            pendingDirectEmail.sendAttemptContent !== contentSnapshot
        ) {
            throw new Error(
                "This email already has a send attempt. Check Gmail Sent before changing its content or creating another email."
            );
        }

        const approval = await postJSON("/api/approve-email-send", content);
        if (!approval.success || !approval.approval_id) {
            throw new Error(approval.message || "Email approval could not be created.");
        }

        if (!pendingDirectEmail.sendAttemptContent) {
            pendingDirectEmail.sendAttemptContent = contentSnapshot;
        }

        if (box) box.disabled = true;
        if (subjectBox) subjectBox.disabled = true;

        if (button) button.textContent = "Sending approved email…";

        const result = await postJSON("/api/send-email", {
            ...content,
            approval_id: approval.approval_id,
            idempotency_key: pendingDirectEmail.idempotencyKey
        });

        if (result.status !== "success" && !result.success) {
            throw new Error(result.message || result.error || "Email was not sent.");
        }

        const status = document.getElementById("emailExecutionStatus");
        if (status) {
            status.innerHTML =
                `<div class="glass-card" role="status" style="color:#34d399;">✅ Email sent successfully to ${escapeHTML(pendingDirectEmail.toEmail)}.</div>`;
        }

        pendingDirectEmail = null;
        showToast("✅ Email sent successfully.");
    } catch (error) {
        if (button) {
            button.disabled = false;
            button.textContent = "Approve & Send Email";
        }
        showToast(error.message || "Email was not sent.");
    } finally {
        isSendingEmail = false;
    }
}

/* ==========================================
   CHAT HISTORY
========================================== */

function renderHistoryList() {
    const list = document.getElementById("historyList");
    if (!list) return;

    list.replaceChildren();

    chatHistory
        .filter((message) => message && message.sender === "user")
        .forEach((message) => {
            const item = document.createElement("div");
            item.className = "history-item";
            item.textContent = `💬 ${String(message.text || "")}`;
            list.appendChild(item);
        });
}

function clearHistory() {
    chatHistory = [];

    try {
        localStorage.removeItem("inklur_history");
        localStorage.removeItem("dopilot_history");
    } catch {
        // Storage may be disabled.
    }

    renderHistoryList();

    const status = document.getElementById("demoStatus");
    if (status) {
        status.style.display = "block";
        status.innerHTML =
            '<div class="glass-card" role="status">Started a fresh conversation.</div>';
    }
}

/* ==========================================
   LOGIN / SIGNUP MODAL
========================================== */


function initModalControls() {
    const modal = document.getElementById("authModal");
    if (!modal) return;

    modal.addEventListener("click", (event) => {
        if (event.target === modal) closeAuthModal();
    });

    document.addEventListener("keydown", (event) => {
        if (modal.getAttribute("aria-hidden") === "true") return;
        if (event.key === "Escape") {
            closeAuthModal();
            return;
        }
        if (event.key !== "Tab") return;

        const controls = modal.querySelectorAll(
            'button:not([disabled]), input:not([disabled]), a[href], textarea:not([disabled])'
        );
        if (!controls.length) {
            event.preventDefault();
            modal.focus();
            return;
        }

        const first = controls[0];
        const last = controls[controls.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    });
}

function openAuthModal(mode) {
    const modal = document.getElementById("authModal");
    if (!modal) return;

    previousFocus = document.activeElement;
    modal.style.display = "flex";
    modal.setAttribute("aria-hidden", "false");
    toggleAuthMode(mode || "login");

    const selector = mode === "signup" ? "#signupName" : "#loginEmail";
    setTimeout(() => modal.querySelector(selector)?.focus(), 0);
}

function closeAuthModal() {
    const modal = document.getElementById("authModal");
    if (!modal) return;

    modal.style.display = "none";
    modal.setAttribute("aria-hidden", "true");
    clearAuthAlert();

    if (previousFocus && typeof previousFocus.focus === "function") {
        previousFocus.focus();
    }
}

function toggleAuthMode(mode) {
    const modal = document.getElementById("authModal");
    const login = document.getElementById("loginFormContainer");
    const signup = document.getElementById("signupFormContainer");
    if (!login || !signup) return;

    const isLogin = mode === "login";
    login.style.display = isLogin ? "block" : "none";
    signup.style.display = isLogin ? "none" : "block";
    modal?.setAttribute("aria-labelledby", isLogin ? "loginHeading" : "signupHeading");
    clearAuthAlert();
}

function showAuthAlert(msg, isError = true) {
    const alertBox = document.getElementById("authAlert");
    if (alertBox) {
        alertBox.style.color = isError ? "#f87171" : "#4ade80";
        alertBox.innerText = msg;
    }
}

function clearAuthAlert() {
    const alertBox = document.getElementById("authAlert");
    if (alertBox) alertBox.innerText = "";
}

async function handleLogin(event) {
    event?.preventDefault();
    const email = document.getElementById("loginEmail")?.value.trim() || "";
    const password = document.getElementById("loginPassword")?.value || "";

    if (!email || !password) {
        showAuthAlert("Please enter both email and password.");
        return;
    }

    try {
        const data = await postJSON("/api/login", { email, password }, 20000);
        if (!data.success || !data.user) {
            showAuthAlert(data.message || "Invalid credentials.");
            return;
        }

        savePublicUser(data.user);
        setWorkspaceAccess(true);
        showAuthAlert("Login successful.", false);
        updateNavUI();
        startEmailPolling();
        setTimeout(closeAuthModal, 500);
    } catch (error) {
        showAuthAlert(friendlyNetworkError(error));
    }
}

async function handleSignup(event) {
    event?.preventDefault();
    const name = document.getElementById("signupName")?.value.trim() || "";
    const email = document.getElementById("signupEmail")?.value.trim() || "";
    const password = document.getElementById("signupPassword")?.value || "";

    if (!name || !email || !password) {
        showAuthAlert("All fields are required.");
        return;
    }
    if (password.length < 12) {
        showAuthAlert("Use a password with at least 12 characters.");
        return;
    }

    try {
        const data = await postJSON("/api/signup", { name, email, password }, 20000);
        if (!data.success) {
            showAuthAlert(data.message || "Signup failed.");
            return;
        }

        showAuthAlert("Account created. You can now log in.", false);
        toggleAuthMode("login");
        const loginEmail = document.getElementById("loginEmail");
        if (loginEmail) {
            loginEmail.value = email;
            loginEmail.focus();
        }
    } catch (error) {
        showAuthAlert(friendlyNetworkError(error));
    }
}

async function handleLogout(event) {
    if (event) event.stopPropagation();

    stopEmailPolling();
    clearPublicUser();
    setWorkspaceAccess(false);
    pendingIncomingEmail = null;
    pendingDirectEmail = null;
    currentPendingAction = null;
    currentApprovalId = null;
    updateNavUI();
    showToast("\U0001f44b You've been logged out.");

    try {
        await postJSON("/api/logout", {});
    } catch (error) {
        console.warn("Server logout request failed:", error);
    }
}

function toggleProfileDropdown(event, forceState) {
    if (event) event.stopPropagation();
    const dropdown = document.getElementById("profileDropdown");
    if (!dropdown) return;

    if (typeof forceState === "boolean") {
        dropdown.classList.toggle("show", forceState);
    } else {
        dropdown.classList.toggle("show");
    }
}

document.addEventListener("click", function (event) {
    const clickedInsideProfile =
        event.target instanceof Element &&
        event.target.closest(".profile-menu-container");

    if (clickedInsideProfile) return;

    const dropdown = document.getElementById("profileDropdown");
    if (dropdown && dropdown.classList.contains("show")) {
        dropdown.classList.remove("show");
    }
});


function renderGmailStatus() {
    const status = document.getElementById("gmailMenuStatus");
    const button = document.getElementById("gmailMenuButton");

    if (!status || !button) return;

    if (gmailConnected) {
        status.textContent = gmailAddress
            ? `Connected: ${gmailAddress}`
            : "Gmail is connected.";
        button.textContent = "Disconnect Gmail";
        button.classList.add("gmail-disconnect-button");
    } else {
        status.textContent = "Gmail is not connected.";
        button.textContent = "Connect Gmail";
        button.classList.remove("gmail-disconnect-button");
    }
}

async function refreshGmailStatus() {
    if (!currentUser) return;

    const accountEmail = currentUser.email;
    const status = document.getElementById("gmailMenuStatus");

    if (status) status.textContent = "Checking Gmail connection...";

    try {
        const data = await getJSON("/api/gmail/status");

        if (!currentUser || currentUser.email !== accountEmail) return;

        gmailConnected = data.connected === true;
        gmailAddress = gmailConnected ? (data.gmail_address || null) : null;
        renderGmailStatus();
    } catch (error) {
        if (currentUser?.email !== accountEmail) return;

        if (status) status.textContent = "Gmail status unavailable.";
        console.warn("Could not load Gmail connection status:", error);
    }
}

async function gmailConnectionAction() {
    if (!currentUser) {
        showToast("Please log in before connecting Gmail.");
        return;
    }

    if (gmailConnected) {
        if (!confirm("Disconnect Gmail from your Inklur account?")) return;

        const button = document.getElementById("gmailMenuButton");
        if (button) button.disabled = true;

        try {
            const result = await postJSON("/api/gmail/disconnect", {});

            if (!result.success) {
                throw new Error(result.message || "Could not disconnect Gmail.");
            }

            gmailConnected = false;
            gmailAddress = null;
            renderGmailStatus();
            showToast("Gmail disconnected successfully.");
        } catch (error) {
            showToast(friendlyNetworkError(error));
            await refreshGmailStatus();
        } finally {
            if (button) button.disabled = false;
        }

        return;
    }

    const button = document.getElementById("gmailMenuButton");
    if (button) {
        button.disabled = true;
        button.textContent = "Opening Google...";
    }

    try {
        const data = await getJSON("/api/gmail/connect");

        if (!data.success || !data.authorization_url) {
            throw new Error("Could not start Google connection.");
        }

        window.location.href = data.authorization_url;
    } catch (error) {
        showToast(friendlyNetworkError(error));
        if (button) button.disabled = false;
        renderGmailStatus();
    }
}

function handleGmailCallbackNotice() {
    const params = new URLSearchParams(window.location.search);
    const result = params.get("gmail");

    if (!result) return;

    window.history.replaceState(
        {},
        document.title,
        window.location.pathname + window.location.hash
    );

    if (result === "connected") {
        showToast("Gmail connected successfully!");
        refreshGmailStatus();
    } else if (result === "cancelled") {
        showToast("Gmail connection was cancelled.");
    } else if (result === "login_required") {
        showToast("Please log in again, then connect Gmail.");
    } else {
        showToast("Gmail connection failed. Please try again.");
    }
}

function updateNavUI() {
    const navContainer = document.getElementById("authNavContainer");
    if (!navContainer) return;

    if (currentUser) {
        navContainer.innerHTML = `
            <div class="profile-menu-container">
                <div class="profile-badge" onclick="toggleProfileDropdown(event, true)">
                    <span>👤 ${escapeHTML(currentUser.name || "User")}</span>
                    <span style="font-size: 0.7rem; color: #94a3b8;">▼</span>
                </div>

                <div class="profile-dropdown" id="profileDropdown">
                    <button type="button" onclick="event.preventDefault(); event.stopPropagation(); openProfileSettings()">Edit Profile</button>
                    <div class="gmail-menu-section">
                        <div id="gmailMenuStatus" class="gmail-menu-status">Checking Gmail connection...</div>
                        <button type="button" id="gmailMenuButton" class="gmail-menu-button"
                            onclick="event.preventDefault(); event.stopPropagation(); gmailConnectionAction()">
                            Connect Gmail
                        </button>
                    </div>
                    <button type="button" onclick="event.preventDefault(); event.stopPropagation(); joinEarlyAccess('Early Access')">⚡ Early Access</button>
                    <button type="button" class="logout-btn" onclick="event.preventDefault(); handleLogout(event)">🚪 Logout</button>
                </div>
            </div>
        `;
        refreshGmailStatus();
    } else {
        gmailConnected = false;
        gmailAddress = null;
        navContainer.innerHTML = `
            <button class="btn-header" style="background: transparent; border: 1px solid #334155; color: #f8fafc;" onclick="openAuthModal('login')">
                Login / Sign Up
            </button>
        `;
    }
}

function openProfileSettings() {
    showToast("✏️ Edit profile feature coming soon!");
}

function togglePasswordVisibility(inputId, btn) {
    const input = document.getElementById(inputId);
    if (!input) return;

    if (input.type === "password") {
        input.type = "text";
        if (btn) btn.innerHTML = '<span aria-hidden="true">🙈</span>';
    } else {
        input.type = "password";
        if (btn) btn.innerHTML = '<span aria-hidden="true">👁️</span>';
    }
}


/* ==========================================
   BROWSER SCREENSHOT PREVIEW
========================================== */

function renderBrowserScreenshot(dataURL, altText, label, siteTitle = "", siteURL = "") {
    if (typeof dataURL !== "string" || !dataURL.startsWith("data:image/")) {
        return "";
    }

    let hostname = "Browser";
    let address = "";
    let secure = false;

    try {
        const parsedURL = new URL(String(siteURL));
        if (parsedURL.protocol === "https:" || parsedURL.protocol === "http:") {
            hostname = parsedURL.hostname.replace(/^www\./i, "");
            address = parsedURL.host + parsedURL.pathname + parsedURL.search;
            secure = parsedURL.protocol === "https:";
        }
    } catch (_) {
        // Keep the safe generic browser label when the URL is invalid.
    }

    const pageName = String(siteTitle || hostname).slice(0, 180);

    return `
        <section class="browser-preview">
            <div class="browser-preview__chrome">
                <div class="browser-preview__topbar">
                    <div class="browser-preview__dots" aria-hidden="true">
                        <span></span><span></span><span></span>
                    </div>
                    <div class="browser-preview__tab" title="${escapeHTML(pageName)}">
                        <span class="browser-preview__tab-icon">&#9673;</span>
                        <span>${escapeHTML(pageName)}</span>
                    </div>
                </div>
                <div class="browser-preview__toolbar">
                    <span class="browser-preview__nav-icon" aria-hidden="true">&#8249;</span>
                    <span class="browser-preview__nav-icon" aria-hidden="true">&#8250;</span>
                    <span class="browser-preview__nav-icon" aria-hidden="true">&#8635;</span>
                    <div class="browser-preview__address" title="${escapeHTML(address)}">
                        <span class="browser-preview__security">${secure ? "&#128274;" : "&#9432;"}</span>
                        <span>${escapeHTML(address || hostname)}</span>
                    </div>
                </div>
            </div>
            <div class="browser-preview__content">
                <div class="browser-preview__site-label">
                    <span>${escapeHTML(hostname)}</span>
                    <span>${escapeHTML(label || "Browser result")}</span>
                </div>
                <button
                    type="button"
                    class="browser-preview__open"
                    onclick="openScreenshotViewer(this)"
                    aria-label="Expand screenshot: ${escapeHTML(altText)}">
                    <img src="${dataURL}" alt="${escapeHTML(altText)}" loading="lazy">
                    <span class="browser-preview__hint">Click to expand</span>
                </button>
            </div>
        </section>
    `;
}

function openScreenshotViewer(trigger) {
    const previewImage = trigger?.querySelector("img");
    const imageSource = previewImage?.src || "";

    if (!/^data:image\/(?:jpeg|png);base64,/.test(imageSource)) {
        return;
    }

    const existing = document.getElementById("browserScreenshotViewer");
    if (existing) existing.remove();

    // Native modal dialog opens in the browser's top layer.
    const viewer = document.createElement("dialog");
    viewer.id = "browserScreenshotViewer";
    viewer.className = "browser-screenshot-viewer";
    viewer.setAttribute("aria-label", "Expanded browser screenshot");

    const closeButton = document.createElement("button");
    closeButton.type = "button";
    closeButton.className = "browser-screenshot-viewer__close";
    closeButton.textContent = "Close";
    closeButton.setAttribute("aria-label", "Close expanded screenshot");

    const image = document.createElement("img");
    image.src = imageSource;
    image.alt = previewImage.alt || "Expanded browser screenshot";

    viewer.append(closeButton, image);
    document.body.appendChild(viewer);

    function closeViewer() {
        if (viewer.open) viewer.close();
        viewer.remove();
        trigger?.focus();
    }

    closeButton.addEventListener("click", closeViewer);

    // Clicking the dark area outside the image closes the viewer.
    viewer.addEventListener("click", event => {
        if (event.target === viewer) closeViewer();
    });

    viewer.addEventListener("close", () => {
        viewer.remove();
        trigger?.focus();
    }, { once: true });

    // Native dialog handles Escape automatically.
    viewer.showModal();
    closeButton.focus();
}
