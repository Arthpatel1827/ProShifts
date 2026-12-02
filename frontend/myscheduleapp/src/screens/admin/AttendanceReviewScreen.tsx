// Manager: who hasn't clocked in, eating periods due, hours toward overtime, and attendance
// exceptions to acknowledge or close (with a note). The web Compliance page has the full view.
import React, { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, Alert, Modal, Pressable, RefreshControl, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import { colors } from '../../theme/colors';
import { AttendanceDashboard, AttendanceExceptionItem, ComplianceAPI } from '../../api/api';
import { hoursText, kindLabel, noteOk, SEVERITY_COLORS, shortDate } from '../../utils/attendanceText';

const time = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

export default function AttendanceReviewScreen({ navigation, route }: any) {
    const locationId: number = route.params?.locationId;
    const [dash, setDash] = useState<AttendanceDashboard | null>(null);
    const [items, setItems] = useState<AttendanceExceptionItem[]>([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const [closing, setClosing] = useState<AttendanceExceptionItem | null>(null);
    const [note, setNote] = useState('');

    const load = useCallback(async () => {
        setError(null);
        try {
            const [d, e] = await Promise.all([ComplianceAPI.dashboard(locationId), ComplianceAPI.exceptions(locationId)]);
            setDash(d.data);
            setItems(e.data.exceptions);
        } catch (err: any) {
            setError(err?.response?.data?.error ?? 'Could not load attendance');
        } finally {
            setLoading(false);
        }
    }, [locationId]);
    useEffect(() => { load(); }, [load]);

    const change = async (item: AttendanceExceptionItem, status: AttendanceExceptionItem['status'], n?: string) => {
        try {
            const { data } = await ComplianceAPI.setStatus(item.exception_id, status, n);
            setItems((list) => (status === 'resolved' || status === 'dismissed')
                ? list.filter((x) => x.exception_id !== item.exception_id)
                : list.map((x) => (x.exception_id === item.exception_id ? data : x)));
            return true;
        } catch (err: any) {
            Alert.alert('Could not update', err?.response?.data?.error ?? 'Try again');
            return false;
        }
    };

    const b = dash?.breaks, a = dash?.attendance;
    const nearOt = dash?.hours.filter((h) => !h.exempt && h.status !== 'ok') ?? [];
    const lateOut = a?.working.filter((w) => w.minutes_past_shift_end != null) ?? [];
    return (
        <SafeAreaView style={s.safe}>
            <View style={s.header}>
                <Pressable onPress={() => navigation.goBack()} hitSlop={10} accessibilityLabel="Back">
                    <Ionicons name="arrow-back" size={22} color={colors.text} />
                </Pressable>
                <Text style={s.title}>Attendance</Text>
                <View style={{ width: 22 }} />
            </View>
            {loading ? <ActivityIndicator style={{ marginTop: 40 }} color={colors.primary} /> : (
                <ScrollView contentContainerStyle={s.body} refreshControl={<RefreshControl refreshing={false} onRefresh={load} />}>
                    {error && <Text style={s.error}>{error}</Text>}
                    {dash && (
                        <View style={s.stats}>
                            <Stat label="Working" value={a!.working.length} color="#10B981" />
                            <Stat label="Not in" value={a!.not_clocked_in.length} color={a!.not_clocked_in.length ? '#DC2626' : colors.gray} />
                            <Stat label="Breaks due" value={b!.approaching.length + b!.overdue.length} color={b!.overdue.length ? '#DC2626' : '#D97706'} />
                            <Stat label="To review" value={items.length} color={items.length ? '#D97706' : colors.gray} />
                        </View>
                    )}

                    {a && a.not_clocked_in.length > 0 && <Section title="Not clocked in" />}
                    {a?.not_clocked_in.map((r) => <Line key={`${r.shift_id}-${r.user_id}`} name={r.name} right={`${hoursText((r.minutes_late ?? 0) / 60)} late`} danger />)}

                    {lateOut.length > 0 && <Section title="Still clocked in after shift" />}
                    {lateOut.map((w) => <Line key={`p${w.entry_id}`} name={w.name} right={`ended ${hoursText((w.minutes_past_shift_end ?? 0) / 60)} ago`} danger />)}

                    {b && (b.overdue.length > 0 || b.approaching.length > 0) && <Section title="Eating periods" />}
                    {b?.overdue.map((w) => <Line key={`o${w.entry_id}`} name={w.name} right={`${hoursText(w.minutes_since_eating / 60)} without one`} danger />)}
                    {b?.approaching.map((w) => <Line key={`a${w.entry_id}`} name={w.name} right={`due by ${time(w.eating_due_at)}`} />)}

                    {nearOt.length > 0 && <Section title="Overtime this week" />}
                    {nearOt.map((h) => (
                        <Line key={h.user_id} name={h.name} danger={h.status === 'overtime'}
                              right={h.status === 'overtime' ? `${hoursText(h.overtime_hours)} overtime` : `${hoursText(h.worked_hours)} worked${h.projected_hours ? `, ${h.projected_hours} h scheduled` : ''}`} />
                    ))}

                    <Section title="To review" />
                    {items.length === 0 && <Text style={s.hint}>Nothing to review.</Text>}
                    {items.map((x) => (
                        <View key={x.exception_id} style={s.item}>
                            <View style={[s.dot, { backgroundColor: SEVERITY_COLORS[x.severity] }]} />
                            <View style={{ flex: 1 }}>
                                <Text style={s.itemTitle}>{x.name} · {kindLabel(x.kind)}</Text>
                                <Text style={s.hint}>{shortDate(x.occurred_on)} · {x.description}</Text>
                                <View style={s.actions}>
                                    {x.status === 'open' && (
                                        <Pressable onPress={() => change(x, 'acknowledged')} style={s.btn}><Text style={s.btnText}>Acknowledge</Text></Pressable>
                                    )}
                                    {x.status === 'acknowledged' && <Text style={s.hint}>Acknowledged</Text>}
                                    <Pressable onPress={() => { setNote(''); setClosing(x); }} style={[s.btn, s.btnPrimary]}>
                                        <Text style={[s.btnText, { color: '#fff' }]}>Resolve</Text>
                                    </Pressable>
                                </View>
                            </View>
                        </View>
                    ))}
                    {dash && <Text style={[s.hint, { marginTop: 20 }]}>{dash.disclaimer}</Text>}
                </ScrollView>
            )}

            <Modal visible={!!closing} transparent animationType="fade" onRequestClose={() => setClosing(null)}>
                <View style={s.backdrop}>
                    <View style={s.modal}>
                        <Text style={s.itemTitle}>Resolve: {closing?.name}</Text>
                        <Text style={s.hint}>{closing?.description}</Text>
                        <TextInput value={note} onChangeText={setNote} placeholder="What happened? (kept in the history)"
                                   style={s.input} multiline accessibilityLabel="Note" />
                        <View style={s.actions}>
                            <Pressable onPress={() => setClosing(null)} style={s.btn}><Text style={s.btnText}>Cancel</Text></Pressable>
                            <Pressable disabled={!noteOk(note)} onPress={async () => { if (closing && (await change(closing, 'resolved', note))) setClosing(null); }}
                                       style={[s.btn, s.btnPrimary, !noteOk(note) && { opacity: 0.5 }]}>
                                <Text style={[s.btnText, { color: '#fff' }]}>Resolve</Text>
                            </Pressable>
                        </View>
                    </View>
                </View>
            </Modal>
        </SafeAreaView>
    );
}

function Stat({ label, value, color }: { label: string; value: number; color: string }) {
    return (
        <View style={s.stat}>
            <Text style={[s.statValue, { color }]}>{value}</Text>
            <Text style={s.statLabel}>{label}</Text>
        </View>
    );
}

function Section({ title }: { title: string }) {
    return <Text style={s.section}>{title}</Text>;
}

function Line({ name, right, danger }: { name: string; right: string; danger?: boolean }) {
    return (
        <View style={s.line}>
            <Text style={s.lineName}>{name}</Text>
            <Text style={[s.lineRight, danger && { color: '#DC2626' }]}>{right}</Text>
        </View>
    );
}

const s = StyleSheet.create({
    safe: { flex: 1, backgroundColor: '#F8F8FC' },
    header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 16, paddingVertical: 12 },
    title: { fontSize: 18, fontWeight: '800', color: colors.text },
    body: { padding: 16, paddingBottom: 40 },
    error: { color: colors.error, marginBottom: 12 },
    stats: { flexDirection: 'row', backgroundColor: '#fff', borderRadius: 16, paddingVertical: 14 },
    stat: { flex: 1, alignItems: 'center' },
    statValue: { fontSize: 22, fontWeight: '800' },
    statLabel: { fontSize: 11, color: colors.gray, marginTop: 2 },
    section: { fontSize: 12, fontWeight: '800', color: colors.gray, textTransform: 'uppercase', marginTop: 22, marginBottom: 8 },
    hint: { fontSize: 12, color: colors.gray, marginTop: 2 },
    line: { flexDirection: 'row', justifyContent: 'space-between', backgroundColor: '#fff', borderRadius: 12, padding: 12, marginBottom: 6 },
    lineName: { fontSize: 14, fontWeight: '700', color: colors.text },
    lineRight: { fontSize: 13, color: colors.gray },
    item: { flexDirection: 'row', gap: 10, backgroundColor: '#fff', borderRadius: 12, padding: 12, marginBottom: 8 },
    dot: { width: 8, height: 8, borderRadius: 4, marginTop: 6 },
    itemTitle: { fontSize: 14, fontWeight: '700', color: colors.text },
    actions: { flexDirection: 'row', gap: 8, marginTop: 10, alignItems: 'center' },
    btn: { paddingHorizontal: 14, paddingVertical: 9, borderRadius: 999, borderWidth: 1.5, borderColor: colors.inputBorder },
    btnPrimary: { backgroundColor: colors.primary, borderColor: colors.primary },
    btnText: { fontSize: 13, fontWeight: '700', color: colors.text },
    backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.35)', justifyContent: 'center', padding: 24 },
    modal: { backgroundColor: '#fff', borderRadius: 16, padding: 18 },
    input: { minHeight: 80, borderWidth: 1.5, borderColor: colors.inputBorder, borderRadius: 12, padding: 12, marginTop: 12, textAlignVertical: 'top' },
});
