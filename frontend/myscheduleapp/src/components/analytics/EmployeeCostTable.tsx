// Analytics → "Hours & cost by employee": one row per person for one store and week.
// Data from GET /admin/analytics/employees (backend/services/employee_hours_service.py).
import React from 'react';
import { ActivityIndicator, StyleSheet, Text, View } from 'react-native';
import { colors } from '../../theme/colors';

export type EmployeeHoursRow = {
    user_id: number;
    name: string;
    role?: string | null;
    hourly_rate: number | null;
    scheduled_hours: number;
    worked_hours: number;
    on_the_clock: boolean;
    overtime_hours: number;
    max_hours_week?: number | null;
    scheduled_cost: number | null;
    worked_cost: number | null;
    loaned_from?: string | null;
};
export type EmployeeHoursData = {
    location_name: string;
    week_start: string;
    overtime_threshold: number;
    employees: EmployeeHoursRow[];
    totals: { scheduled_hours: number; worked_hours: number; overtime_hours: number;
              scheduled_cost: number; worked_cost: number };
    missing_rates: string[];
};

const money = (n: number | null | undefined) =>
    n == null ? '—' : `$${n.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;
const hrs = (n: number) => `${Math.round(n * 10) / 10}h`;

function weekLabel(isoMonday: string) {
    const [y, m, d] = isoMonday.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString('en-CA', { month: 'short', day: 'numeric' });
}

export default function EmployeeCostTable({ data, loading }: { data: EmployeeHoursData | null; loading: boolean }) {
    return (
        <View style={s.card}>
            <Text style={s.title}>Hours & cost by employee</Text>
            <Text style={s.sub}>
                {data ? `Week of ${weekLabel(data.week_start)} · ${data.location_name}` : 'This week'}
            </Text>
            {loading && !data ? (
                <ActivityIndicator color={colors.primary} style={{ marginVertical: 16 }} />
            ) : !data || data.employees.length === 0 ? (
                <Text style={s.empty}>Nobody is scheduled at this store this week.</Text>
            ) : (
                <>
                    <View style={[s.row, s.head]}>
                        <Text style={[s.cell, s.nameCol, s.headText]}>Employee</Text>
                        <Text style={[s.cell, s.num, s.headText]}>Sched.</Text>
                        <Text style={[s.cell, s.num, s.headText]}>Worked</Text>
                        <Text style={[s.cell, s.money, s.headText]}>Cost</Text>
                    </View>
                    {data.employees.map(r => (
                        <View key={r.user_id} style={s.row}>
                            <View style={[s.cell, s.nameCol]}>
                                <Text style={s.name} numberOfLines={1}>{r.name}</Text>
                                <Text style={s.meta} numberOfLines={1}>
                                    {r.loaned_from ? `Borrowed · ${r.loaned_from}` : (r.role ?? 'Staff')}
                                    {r.hourly_rate != null ? ` · $${r.hourly_rate}/h` : ' · no rate'}
                                </Text>
                                {(r.overtime_hours > 0 || r.on_the_clock ||
                                  (r.max_hours_week != null && r.scheduled_hours > r.max_hours_week)) && (
                                    <View style={s.tags}>
                                        {r.overtime_hours > 0 && <Text style={[s.tag, s.ot]}>OT {hrs(r.overtime_hours)}</Text>}
                                        {r.max_hours_week != null && r.scheduled_hours > r.max_hours_week && (
                                            <Text style={[s.tag, s.ot]}>Over {r.max_hours_week}h max</Text>
                                        )}
                                        {r.on_the_clock && <Text style={[s.tag, s.live]}>On the clock</Text>}
                                    </View>
                                )}
                            </View>
                            <Text style={[s.cell, s.num, s.value]}>{hrs(r.scheduled_hours)}</Text>
                            <Text style={[s.cell, s.num, s.value]}>{hrs(r.worked_hours)}</Text>
                            <View style={[s.cell, s.money]}>
                                <Text style={s.value}>{money(r.scheduled_cost)}</Text>
                                <Text style={s.meta}>{money(r.worked_cost)} worked</Text>
                            </View>
                        </View>
                    ))}
                    <View style={[s.row, s.total]}>
                        <Text style={[s.cell, s.nameCol, s.totalText]}>Total</Text>
                        <Text style={[s.cell, s.num, s.totalText]}>{hrs(data.totals.scheduled_hours)}</Text>
                        <Text style={[s.cell, s.num, s.totalText]}>{hrs(data.totals.worked_hours)}</Text>
                        <View style={[s.cell, s.money]}>
                            <Text style={s.totalText}>{money(data.totals.scheduled_cost)}</Text>
                            <Text style={s.meta}>{money(data.totals.worked_cost)} worked</Text>
                        </View>
                    </View>
                    <Text style={s.note}>
                        Scheduled = paid shift hours here (breaks out). Worked = finished clock-ins.
                        Cost = hours × each person's rate. OT counts the whole week at every store
                        (over {data.overtime_threshold}h).
                        {data.missing_rates.length > 0 ? ` No pay rate set for ${data.missing_rates.join(', ')}.` : ''}
                    </Text>
                </>
            )}
        </View>
    );
}

const s = StyleSheet.create({
    card: {
        backgroundColor: '#fff', borderRadius: 16, padding: 16, marginBottom: 12,
        borderWidth: 1, borderColor: '#EFEFEF',
        shadowColor: '#000', shadowOpacity: 0.03, shadowRadius: 4, elevation: 1,
    },
    title: { fontSize: 15, fontWeight: '700', color: colors.text },
    sub: { fontSize: 12, color: colors.gray, marginBottom: 10, marginTop: 2 },
    empty: { fontSize: 13, color: colors.gray, paddingVertical: 12 },
    row: { flexDirection: 'row', alignItems: 'flex-start', paddingVertical: 8, borderBottomWidth: 1, borderBottomColor: '#F5F5F5' },
    head: { paddingVertical: 6 },
    headText: { fontSize: 11, color: colors.gray, fontWeight: '600' },
    cell: { paddingHorizontal: 2 },
    nameCol: { flex: 1, minWidth: 0 },
    num: { width: 54, textAlign: 'right' },
    money: { width: 76, alignItems: 'flex-end' },
    name: { fontSize: 13, fontWeight: '600', color: colors.text },
    meta: { fontSize: 11, color: colors.gray, marginTop: 1 },
    value: { fontSize: 13, fontWeight: '600', color: colors.text, textAlign: 'right' },
    tags: { flexDirection: 'row', flexWrap: 'wrap', gap: 4, marginTop: 4 },
    tag: { fontSize: 10, fontWeight: '700', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 999, overflow: 'hidden' },
    ot: { color: colors.warning, backgroundColor: colors.warning + '18' },
    live: { color: colors.success, backgroundColor: colors.success + '18' },
    total: { borderBottomWidth: 0, borderTopWidth: 1, borderTopColor: '#E5E5E5' },
    totalText: { fontSize: 13, fontWeight: '800', color: colors.text, textAlign: 'right' },
    note: { fontSize: 11, color: colors.gray, marginTop: 8, lineHeight: 15 },
});
