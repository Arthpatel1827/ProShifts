// src/api/api.ts
import axios from 'axios';
import { API_BASE_URL } from '../config/env';
import { getAccessToken, getRefreshToken, setTokens, clearTokens } from '../utils/secureStore';
export { describeApiError } from '../utils/apiError';
import { clearStoredCredentials } from '../utils/biometrics';
import { emitSessionExpired, isAuthEndpoint, isSessionRejected } from '../utils/sessionEvents';

// ── Axios instance ─────────────────────────────────────────────────────────────
export const api = axios.create({ baseURL: API_BASE_URL, timeout: 15000 });

// Attach JWT to every request
api.interceptors.request.use(async (config) => {
    const token = await getAccessToken();
    if (token) config.headers.Authorization = `Bearer ${token}`;
    return config;
});

// One refresh at a time: a screen that fires ten requests with a dead token must not send
// ten refreshes. Every waiting request reuses the same new access token.
let refreshing: Promise<string> | null = null;

async function refreshAccessToken(): Promise<string> {
    const refreshToken = await getRefreshToken();
    if (!refreshToken) throw new Error('No refresh token');
    const { data } = await axios.post(
        `${API_BASE_URL}/auth/refresh`,
        {},
        { headers: { Authorization: `Bearer ${refreshToken}` }, timeout: 15000 }
    );
    await setTokens(data.access_token, refreshToken);
    return data.access_token;
}

// A rejected session (expired / revoked / signed by another server) → try one refresh and replay
// the request. If that fails too, the stored session is dead: clear it and tell the app to sign
// the user out, so they land on the login screen instead of a screen where nothing loads.
api.interceptors.response.use(
    (res) => res,
    async (error) => {
        const original = error.config;
        if (!original || original._retry || isAuthEndpoint(original.url) || !isSessionRejected(error)) {
            return Promise.reject(error);
        }
        original._retry = true;
        try {
            refreshing = refreshing ?? refreshAccessToken().finally(() => { refreshing = null; });
            const token = await refreshing;
            original.headers.Authorization = `Bearer ${token}`;
            return api(original);
        } catch {
            await clearTokens();
            await clearStoredCredentials();
            emitSessionExpired();
            return Promise.reject(error);
        }
    }
);

// ── Auth API ───────────────────────────────────────────────────────────────────
export const AuthAPI = {
    login: (email: string, password: string) =>
        api.post('/auth/login', { email, password }),

    me: () =>
        api.get('/auth/me'),

    registerOwner: (body: any) =>
        api.post('/auth/register', body),

    logout: () =>
        api.post('/auth/logout'),

    updateProfile: (display_name: string) =>
        api.patch('/auth/profile', { display_name }),

    changePassword: (body: {
        current_password: string;
        new_password: string;
        confirm_password: string;
    }) => api.post('/auth/change-password', body),

    forgotPassword: (email: string) =>
        api.post('/auth/forgot-password', { email }),

    resetPassword: (token: string, new_password: string, confirm_password: string) =>
        api.post('/auth/forgot-password/confirm', { token, new_password, confirm_password }),

    registerPushToken: (push_token: string) =>
        api.post('/notifications/push-token', { push_token }),
};

// ── Admin API ──────────────────────────────────────────────────────────────────
export const AdminAPI = {
    listLocations: () =>
        api.get('/admin/locations'),

    updateLocation: (loc_id: number, body: {
        loc_name?: string;
        loc_address?: string;
        loc_lat?: number | null;
        loc_lng?: number | null;
    }) => api.put(`/admin/locations/${loc_id}`, body),

    listStaff: (location_id: number) =>
        api.get('/admin/staff', { params: { location_id } }),

    getCompany: () =>
        api.get('/admin/company'),

    updatePlan: (plan: 'free' | 'advanced' | 'professional') =>
        api.put('/admin/company/plan', { plan }),

    sendOnboardingInvite: (body: {
        email: string;
        location_id: number;
        position?: string;
    }) => api.post('/onboarding/invite', body),

    // Owner / general manager only. Without confirm: what would happen (a preview).
    transferEmployee: (user_id: number, body: {
        from_location_id: number; to_location_id: number; confirm?: boolean;
    }) => api.post(`/admin/staff/${user_id}/transfer`, body),

    getEmployeeProfile: (user_id: number) =>
        api.get(`/admin/staff/${user_id}/profile`),

    updateEmployeeProfile: (user_id: number, body: {
        hourly_rate?: number | null;
        employment_type?: 'full_time' | 'part_time' | 'casual';
        max_hours_week?: number | null;
        overtime_eligible?: boolean;
        phone?: string;
        emergency_contact?: string;
        emergency_phone?: string;
        notes?: string;
        status?: 'active' | 'inactive';
    }) => api.put(`/admin/staff/${user_id}/profile`, body),
};

// ── Shifts API ─────────────────────────────────────────────────────────────────
export const ShiftsAPI = {
    list: (location_id: number, week_start?: string, status?: string) =>
        api.get('/shifts/', { params: { location_id, week_start, status } }),

    // include_overlapping: also a shift from the night before that runs into the week.
    mine: (week_start?: string, include_overlapping = false) =>
        api.get('/shifts/mine', { params: { week_start, include_overlapping: include_overlapping || undefined } }),

    get: (shift_id: number) =>
        api.get(`/shifts/${shift_id}`),

    create: (body: {
        location_id: number;
        start_time: string;
        end_time: string;
        role_id?: number;
        break_minutes?: number;
        notes?: string;
    }) => api.post('/shifts/', body),

    update: (shift_id: number, body: Partial<{
        start_time: string;
        end_time: string;
        role_id: number;
        break_minutes: number;
        notes: string;
    }>) => api.put(`/shifts/${shift_id}`, body),

    cancel: (shift_id: number) =>
        api.delete(`/shifts/${shift_id}`),

    assign: (shift_id: number, user_id: number, allow_outside_availability = false) =>
        api.post(`/shifts/${shift_id}/assign`,
            allow_outside_availability ? { user_id, allow_outside_availability } : { user_id }),

    unassign: (shift_id: number, user_id: number) =>
        api.delete(`/shifts/${shift_id}/assign`, { data: { user_id } }),

    publish: (location_id: number, week_start: string) =>
        api.post('/shifts/publish', { location_id, week_start }),

    // Publish later: publish_at is store time, "YYYY-MM-DDTHH:MM".
    schedulePublish: (location_id: number, week_start: string, publish_at: string) =>
        api.post<ScheduledPublish>('/shifts/scheduled-publish', { location_id, week_start, publish_at }),

    scheduledPublishes: (location_id: number) =>
        api.get<{ scheduled: ScheduledPublish[] }>('/shifts/scheduled-publish', { params: { location_id } }),

    cancelScheduledPublish: (publish_id: number) =>
        api.delete<ScheduledPublish>(`/shifts/scheduled-publish/${publish_id}`),

    autoSchedule: (location_id: number) =>
        api.get<AutoScheduleSettings>('/shifts/auto-schedule', { params: { location_id } }),

    setAutoSchedule: (body: { location_id: number; enabled: boolean; weekday?: number; time?: string }) =>
        api.put<AutoScheduleSettings>('/shifts/auto-schedule', body),

    laborCost: (location_id: number, week_start: string, hourly_rate?: number) =>
        api.get('/shifts/labor-cost', { params: { location_id, week_start, hourly_rate } }),

    rolesWithStaff: (location_id: number, includeOtherStores = false) =>
        api.get('/shifts/roles-with-staff', {
            params: includeOtherStores ? { location_id, include_other_stores: 1 } : { location_id },
        }),

    bulkWeek: (body: {
        location_id: number;
        week_start: string;
        rows: {
            role_id: number | null;
            user_id: number;
            start_time: string;
            end_time: string;
            days: number[];
            break_minutes?: number;
        }[];
    }) => api.post('/shifts/bulk-week', body),
};

// ── Personal clock-in PIN (for the store's punch-in tablet) ───────────────────
export const KioskAPI = {
    pinStatus: () => api.get('/kiosk/pin'),
    // Your own PIN only (profile → Show). Never anyone else's.
    revealPin: () => api.get('/kiosk/pin/reveal'),
    setPin: (pin: string, confirm: string) => api.put('/kiosk/pin', { pin, confirm }),
    // Managers: a one-time code (10 min) to type on the store tablet, so nobody signs in on it.
    setupCode: (location_id: number, name: string) =>
        api.post('/kiosk/setup-codes', { location_id, name }),
};

// ── Swaps API ──────────────────────────────────────────────────────────────────
export const SwapsAPI = {
    // Create
    requestOpen: (shift_id: number, reason?: string) =>
        api.post('/swaps/open', { shift_id, reason }),

    requestTargeted: (body: {
        shift_id: number;
        receiving_user_id: number;
        offered_shift_id: number;
        reason?: string;
    }) => api.post('/swaps/targeted', body),

    // Resulting-schedule check before sending a swap or an offer
    preview: (body: {
        shift_id?: number;
        receiving_user_id?: number;
        offered_shift_id: number;
        swap_id?: number;
    }) => api.post('/swaps/preview', body),

    // Offer flow
    makeOffer: (swap_id: number, offered_shift_id: number) =>
        api.post(`/swaps/${swap_id}/offer`, { offered_shift_id }),

    retractOffer: (swap_id: number) =>
        api.post(`/swaps/${swap_id}/retract`),

    // Accept / reject / cancel
    accept: (swap_id: number) =>
        api.post(`/swaps/${swap_id}/accept`),

    reject: (swap_id: number) =>
        api.post(`/swaps/${swap_id}/reject`),

    cancel: (swap_id: number) =>
        api.post(`/swaps/${swap_id}/cancel`),

    // Lists
    mySwaps: () =>
        api.get('/swaps/mine'),

    incoming: () =>
        api.get('/swaps/incoming'),

    marketplace: (location_id?: number) =>
        api.get('/swaps/marketplace', { params: { location_id } }),

    myShiftsForOffer: () =>
        api.get('/swaps/my-shifts'),

    colleagues: () =>
        api.get('/swaps/colleagues'),

    colleagueShifts: (colleague_id: number) =>
        api.get(`/swaps/colleague-shifts/${colleague_id}`),

    // Manager
    pendingManager: (location_id: number) =>
        api.get('/swaps/pending-manager', { params: { location_id } }),

    managerDecide: (swap_id: number, approve: boolean, allow_outside_availability = false) =>
        api.post(`/swaps/${swap_id}/decide`, { approve, allow_outside_availability }),
};

// ── Drops API ──────────────────────────────────────────────────────────────────
export const DropsAPI = {
    request: (shift_id: number, reason?: string) =>
        api.post('/drops/', { shift_id, reason }),

    myDrops: () =>
        api.get('/drops/mine'),

    cancel: (drop_id: number) =>
        api.post(`/drops/${drop_id}/cancel`),

    pendingDrops: (location_id: number) =>
        api.get('/drops/pending', { params: { location_id } }),

    decide: (drop_id: number, approve: boolean) =>
        api.post(`/drops/${drop_id}/decide`, { approve }),
};

// ── Notifications API ──────────────────────────────────────────────────────────
export const NotificationsAPI = {
    list: (limit?: number) =>
        api.get('/notifications/', { params: { limit } }),

    markRead: (notif_id: number) =>
        api.post(`/notifications/${notif_id}/read`),

    markAllRead: () =>
        api.post('/notifications/read-all'),
};

// ── Availability API ───────────────────────────────────────────────────────────
export const AvailabilityAPI = {
    getMine: () =>
        api.get('/availability/'),

    create: (body: {
        emp_id: number;
        day_of_week: string;
        start_time: string;
        end_time: string;
    }) => api.post('/availability/', body),

    delete: (availability_id: number) =>
        api.delete(`/availability/${availability_id}`),
};

// ── AI API ─────────────────────────────────────────────────────────────────────
// One assistant answer is usually two or three model calls (ask → look up the schedule →
// answer), and the server allows each of them up to NVIDIA_TIMEOUT_SECONDS (60s by
// default). The app-wide 15s timeout cut these requests off while the server was still
// working, so AI calls get their own, longer one.
export const AI_REQUEST_TIMEOUT_MS = 120000;
const aiOpts = { timeout: AI_REQUEST_TIMEOUT_MS };

export const AIAPI = {
    chat: (body: {
        message: string;
        location_id: number;
        history?: { role: string; content: string }[];
    }) => api.post('/ai/chat', body, aiOpts),

    generateSchedule: (location_id: number, week_start: string) =>
        api.post('/ai/generate-schedule', { location_id, week_start }, aiOpts),

    jobStatus: (job_id: string) =>
        api.get(`/ai/job/${job_id}`),

    predictStaffing: (location_id: number, week_start: string) =>
        api.post('/ai/predict-staffing', { location_id, week_start }, aiOpts),

    swapRecommendations: (swap_id: number, location_id: number) =>
        api.post('/ai/swap-recommendations', { swap_id, location_id }, aiOpts),
};

// ── Time Entry API ─────────────────────────────────────────────────────────────
export const TimeEntryAPI = {
    getActive: () =>
        api.get('/time-entries/active'),

    getHistory: (limit = 30) =>
        api.get('/time-entries/', { params: { limit } }),

    getSettings: () =>
        api.get('/time-entries/settings'),

    getTeamStatus: (location_id: number) =>
        api.get('/time-entries/team-status', { params: { location_id } }),

    clockIn: (body: {
        shift_id?: number;
        latitude?: number;
        longitude?: number;
        pin?: string;
        notes?: string;
    }) => api.post('/time-entries/clock-in', body),

    clockOut: (notes?: string) =>
        api.post('/time-entries/clock-out', { notes }),

    startBreak: () =>
        api.post('/time-entries/break-start'),

    endBreak: () =>
        api.post('/time-entries/break-end'),

    managerClockIn: (user_id: number, shift_id?: number) =>
        api.post('/time-entries/manager/clock-in', { user_id, shift_id }),

    managerClockOut: (user_id: number) =>
        api.post('/time-entries/manager/clock-out', { user_id }),

    updateSettings: (body: {
        clock_in_method?: string;
        break_duration_mins?: number;
        max_breaks_per_shift?: number | null;
        paid_break?: boolean;
        gps_radius_meters?: number;
    }) => api.put('/time-entries/settings', body),

    generatePin: () =>
        api.post('/time-entries/settings/generate-pin'),
};

// ── Analytics API ──────────────────────────────────────────────────────────────
export const AnalyticsAPI = {
    get: (location_id: number, period: 'day' | 'week' | 'month', start_date?: string) =>
        api.get('/admin/analytics/', {
            params: { location_id, period, start_date },
        }),
    // Hours & cost per employee for one store and week (week_start: any day of the week).
    // "Breaks next" for the dashboard: who at this store should go on break first.
    breaks: (location_id: number) =>
        api.get('/admin/analytics/breaks', { params: { location_id } }),
    employees: (location_id: number, week_start: string) =>
        api.get('/admin/analytics/employees', { params: { location_id, week_start } }),
};

// ── Time Off API ───────────────────────────────────────────────────────────────
export const TimeOffAPI = {
    create: (body: {
        start_date: string;
        end_date: string;
        request_type: 'vacation' | 'sick' | 'personal' | 'other';
        reason?: string;
    }) => api.post('/time-off/', body),

    myRequests: () =>
        api.get('/time-off/mine'),

    cancel: (request_id: number) =>
        api.post(`/time-off/${request_id}/cancel`),

    pending: () =>
        api.get('/time-off/pending'),

    decide: (request_id: number, approve: boolean, manager_notes?: string) =>
        api.post(`/time-off/${request_id}/decide`, { approve, manager_notes }),
};

// ── Messaging API ──────────────────────────────────────────────────────────────
export const MessagingAPI = {
    getChannels: () =>
        api.get('/messaging/channels'),

    setupChannels: (location_id?: number) =>
        api.post('/messaging/channels/setup', { location_id }),

    createGroup: (body: {
        name: string;
        member_ids: number[];
        is_broadcast?: boolean;
        description?: string;
    }) => api.post('/messaging/channels/group', body),

    getDM: (user_id: number) =>
        api.post('/messaging/channels/dm', { user_id }),

    createShiftThread: (shift_id: number) =>
        api.post(`/messaging/shifts/${shift_id}/thread`),

    getMessages: (channel_id: number, before_id?: number, limit = 50) =>
        api.get(`/messaging/channels/${channel_id}/messages`, {
            params: { before_id, limit },
        }),

    sendMessage: (channel_id: number, content: string, reply_to_id?: number) =>
        api.post(`/messaging/channels/${channel_id}/messages`, { content, reply_to_id }),

    markRead: (channel_id: number) =>
        api.post(`/messaging/channels/${channel_id}/read`),

    getPinned: (channel_id: number) =>
        api.get(`/messaging/channels/${channel_id}/pinned`),

    getMembers: (channel_id: number) =>
        api.get(`/messaging/channels/${channel_id}/members`),

    addMember: (channel_id: number, user_id: number) =>
        api.post(`/messaging/channels/${channel_id}/members`, { user_id }),

    pinMessage: (message_id: number) =>
        api.post(`/messaging/messages/${message_id}/pin`),

    reactToMessage: (message_id: number, emoji: string) =>
        api.post(`/messaging/messages/${message_id}/react`, { emoji }),
};
// ── Publish later / auto-schedule ────────────────────────────────────────────
export type ScheduledPublish = {
    publish_id: number;
    location_id: number;
    week_start: string;
    publish_at: string;          // UTC ISO
    publish_at_label: string;    // in store time, e.g. "Fri Mar 5, 8:30 AM"
    source: 'manual' | 'auto';
    status: 'pending' | 'done' | 'failed' | 'cancelled';
    result?: { published?: number; copied?: number; left_off?: { name: string | null; shift: string; reason: string }[]; reason?: string } | null;
};

export type AutoScheduleSettings = {
    location_id: number;
    enabled: boolean;
    weekday: number;             // 0 = Monday
    weekday_name: string;
    time: string;                // HH:MM store time
    timezone: string;
    next_run_at: string | null;
    next_run_label: string | null;
    next_week_start: string | null;
    last_run: ScheduledPublish | null;
};

// ── Workforce Rules Engine: attendance, timesheets, exceptions ─────────────────
export type AttendanceExceptionItem = {
    exception_id: number; user_id: number; name: string; kind: string; title: string;
    severity: 'exception' | 'warning' | 'info'; occurred_on: string; minutes: number | null;
    description: string; status: 'open' | 'acknowledged' | 'resolved' | 'dismissed'; resolution_note: string | null;
};

export type MyTimesheet = {
    period: { period_id: number; start_date: string; end_date: string; status: 'open' | 'closed'; current: boolean };
    timesheet: {
        worked_hours: number; regular_hours: number; overtime_hours: number; payable_hours: number;
        scheduled_hours: number; unpaid_eating_minutes: number; paid_eating_minutes: number; rest_break_minutes: number;
        approved: boolean; missing_punches: { entry_id: number; clock_in: string }[];
        entries: { entry_id: number; date: string; clock_in: string; clock_out: string; worked_hours: number;
                   overtime_hours: number; auto_punched_out: boolean; corrected: boolean }[];
    };
};

export type AttendanceDashboard = {
    attendance: {
        working: { user_id: number; name: string; entry_id: number; since: string; on_break: boolean; minutes_since_eating: number; eating_due_at: string; minutes_past_shift_end?: number | null }[];
        not_clocked_in: { user_id: number; name: string; shift_id: number; start: string; minutes_late?: number }[];
    };
    breaks: {
        approaching: { user_id: number; name: string; entry_id: number; eating_due_at: string; minutes_since_eating: number }[];
        overdue: { user_id: number; name: string; entry_id: number; minutes_since_eating: number }[];
    };
    hours: { user_id: number; name: string; worked_hours: number; overtime_hours: number; projected_hours: number | null; status: 'ok' | 'approaching' | 'overtime'; exempt: string | null }[];
    open_exception_total: number;
    disclaimer: string;
};

export const ComplianceAPI = {
    myTimesheet: (date?: string) =>
        api.get<MyTimesheet>('/compliance/my-timesheet', { params: date ? { date } : {} }),

    myExceptions: () =>
        api.get<{ exceptions: AttendanceExceptionItem[] }>('/compliance/exceptions/mine'),

    dashboard: (location_id: number) =>
        api.get<AttendanceDashboard>('/compliance/dashboard', { params: { location_id } }),

    exceptions: (location_id: number, status = 'open,acknowledged') =>
        api.get<{ exceptions: AttendanceExceptionItem[] }>('/compliance/exceptions', { params: { location_id, status } }),

    setStatus: (exception_id: number, status: AttendanceExceptionItem['status'], note?: string) =>
        api.post<AttendanceExceptionItem>(`/compliance/exceptions/${exception_id}/status`, { status, note }),
};
