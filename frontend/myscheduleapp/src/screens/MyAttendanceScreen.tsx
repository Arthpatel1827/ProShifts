// Employee: my pay-period hours, each punch, and any attendance flags about me.
import React, { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, Pressable, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import { colors } from '../theme/colors';
import { AttendanceExceptionItem, ComplianceAPI, MyTimesheet } from '../api/api';
import { hoursText, kindLabel, periodText, SEVERITY_COLORS, shortDate } from '../utils/attendanceText';

const time = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

export default function MyAttendanceScreen({ navigation }: any) {
    const [sheet, setSheet] = useState<MyTimesheet | null>(null);
    const [flags, setFlags] = useState<AttendanceExceptionItem[]>([]);
    const [error, setError] = useState<string | null>(null);
    const [loading, setLoading] = useState(true);

    const load = useCallback(async () => {
        setError(null);
        try {
            const [t, e] = await Promise.all([ComplianceAPI.myTimesheet(), ComplianceAPI.myExceptions()]);
            setSheet(t.data);
            setFlags(e.data.exceptions.slice(0, 20));
        } catch (err: any) {
            setError(err?.response?.data?.error ?? 'Could not load your attendance');
        } finally {
            setLoading(false);
        }
    }, []);
    useEffect(() => { load(); }, [load]);

    const t = sheet?.timesheet;
    return (
        <SafeAreaView style={s.safe}>
            <View style={s.header}>
                <Pressable onPress={() => navigation.goBack()} hitSlop={10} accessibilityLabel="Back">
                    <Ionicons name="arrow-back" size={22} color={colors.text} />
                </Pressable>
                <Text style={s.title}>My attendance</Text>
                <View style={{ width: 22 }} />
            </View>
            {loading ? <ActivityIndicator style={{ marginTop: 40 }} color={colors.primary} /> : (
                <ScrollView contentContainerStyle={s.body} refreshControl={<RefreshControl refreshing={false} onRefresh={load} />}>
                    {error && <Text style={s.error}>{error}</Text>}
                    {sheet && t && (
                        <View style={s.card}>
                            <Text style={s.cardTitle}>Pay period {periodText(sheet.period.start_date, sheet.period.end_date)}</Text>
                            <Text style={s.hint}>{t.approved ? 'Approved by your manager' : sheet.period.status === 'closed' ? 'Closed' : 'Not approved yet'}</Text>
                            <View style={s.stats}>
                                {[['Worked', t.worked_hours], ['Regular', t.regular_hours], ['Overtime', t.overtime_hours], ['Paid', t.payable_hours]].map(([label, v]) => (
                                    <View key={label as string} style={s.stat}>
                                        <Text style={s.statValue}>{hoursText(v as number)}</Text>
                                        <Text style={s.statLabel}>{label as string}</Text>
                                    </View>
                                ))}
                            </View>
                            <Text style={s.hint}>
                                Scheduled {hoursText(t.scheduled_hours)} · unpaid eating periods {t.unpaid_eating_minutes} min · rest breaks {t.rest_break_minutes} min
                            </Text>
                            {t.missing_punches.length > 0 && (
                                <Text style={s.warn}>You have {t.missing_punches.length} punch without a clock-out. Tell your manager.</Text>
                            )}
                        </View>
                    )}

                    <Text style={s.section}>Punches</Text>
                    {t && t.entries.length === 0 && <Text style={s.hint}>No time recorded in this pay period yet.</Text>}
                    {t?.entries.map((e) => (
                        <View key={e.entry_id} style={s.row}>
                            <Text style={s.rowDate}>{shortDate(e.date)}</Text>
                            <Text style={s.rowMain}>{time(e.clock_in)} – {time(e.clock_out)}</Text>
                            <Text style={s.rowHours}>{hoursText(e.worked_hours)}</Text>
                            {e.auto_punched_out && <Text style={s.tag}>auto</Text>}
                            {e.corrected && <Text style={[s.tag, { color: '#D97706' }]}>edited</Text>}
                        </View>
                    ))}

                    <Text style={s.section}>Attendance notes</Text>
                    {flags.length === 0 && <Text style={s.hint}>Nothing flagged. Nice work.</Text>}
                    {flags.map((f) => (
                        <View key={f.exception_id} style={s.flag}>
                            <View style={[s.dot, { backgroundColor: SEVERITY_COLORS[f.severity] }]} />
                            <View style={{ flex: 1 }}>
                                <Text style={s.flagTitle}>{kindLabel(f.kind)} · {shortDate(f.occurred_on)}</Text>
                                <Text style={s.hint}>{f.status === 'resolved' || f.status === 'dismissed' ? `Closed${f.resolution_note ? `: ${f.resolution_note}` : ''}` : 'Your manager will review this.'}</Text>
                            </View>
                        </View>
                    ))}
                </ScrollView>
            )}
        </SafeAreaView>
    );
}

const s = StyleSheet.create({
    safe: { flex: 1, backgroundColor: '#F8F8FC' },
    header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 16, paddingVertical: 12 },
    title: { fontSize: 18, fontWeight: '800', color: colors.text },
    body: { padding: 16, paddingBottom: 40 },
    card: { backgroundColor: '#fff', borderRadius: 16, padding: 16, gap: 6 },
    cardTitle: { fontSize: 16, fontWeight: '800', color: colors.text },
    stats: { flexDirection: 'row', justifyContent: 'space-between', marginVertical: 8 },
    stat: { alignItems: 'center', flex: 1 },
    statValue: { fontSize: 17, fontWeight: '800', color: colors.text },
    statLabel: { fontSize: 11, color: colors.gray, marginTop: 2 },
    hint: { fontSize: 12, color: colors.gray },
    warn: { fontSize: 13, color: colors.error, fontWeight: '600', marginTop: 4 },
    error: { color: colors.error, marginBottom: 12 },
    section: { fontSize: 12, fontWeight: '800', color: colors.gray, textTransform: 'uppercase', marginTop: 22, marginBottom: 8 },
    row: { flexDirection: 'row', alignItems: 'center', gap: 10, backgroundColor: '#fff', borderRadius: 12, padding: 12, marginBottom: 6 },
    rowDate: { width: 52, fontSize: 13, fontWeight: '700', color: colors.text },
    rowMain: { flex: 1, fontSize: 13, color: colors.text },
    rowHours: { fontSize: 13, fontWeight: '700', color: colors.text },
    tag: { fontSize: 11, fontWeight: '700', color: colors.error },
    flag: { flexDirection: 'row', gap: 10, alignItems: 'flex-start', backgroundColor: '#fff', borderRadius: 12, padding: 12, marginBottom: 6 },
    dot: { width: 8, height: 8, borderRadius: 4, marginTop: 5 },
    flagTitle: { fontSize: 14, fontWeight: '700', color: colors.text },
});
