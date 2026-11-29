// "Publish later" and "Auto-schedule" bottom sheets for the manager's Schedule screen.
// Times are the store's clock; the server confirms with a label in store time.
import React, { useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, Modal, Pressable, ScrollView, StyleSheet, Switch, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { colors } from '../../theme/colors';
import { AutoScheduleSettings, ShiftsAPI } from '../../api/api';
import {
    WEEKDAYS, WEEKDAYS_SHORT, dayOptions, formatMinutes, fromHHMM, publishAtValue, stepMinutes, toHHMM,
} from '../../utils/publishTime';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const shortDate = (iso: string | null) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso ?? '');
    return m ? `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}` : iso ?? '';
};
const apiMessage = (e: any, fallback: string) => e?.response?.data?.error ?? fallback;

function Sheet({ visible, title, onClose, children }: {
    visible: boolean; title: string; onClose: () => void; children: React.ReactNode;
}) {
    return (
        <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
            <Pressable style={s.backdrop} onPress={onClose}><View /></Pressable>
            <View style={s.sheet}>
                <View style={s.header}>
                    <Text style={s.title}>{title}</Text>
                    <Pressable onPress={onClose} hitSlop={10} accessibilityLabel="Close">
                        <Ionicons name="close" size={22} color={colors.gray} />
                    </Pressable>
                </View>
                {children}
            </View>
        </Modal>
    );
}

export function TimeStepper({ minutes, onChange }: { minutes: number; onChange: (m: number) => void }) {
    return (
        <View style={s.stepper}>
            <Pressable style={s.stepBtn} onPress={() => onChange(stepMinutes(minutes, -15))} accessibilityLabel="15 minutes earlier">
                <Ionicons name="remove" size={20} color={colors.primary} />
            </Pressable>
            <Text style={s.stepValue}>{formatMinutes(minutes)}</Text>
            <Pressable style={s.stepBtn} onPress={() => onChange(stepMinutes(minutes, 15))} accessibilityLabel="15 minutes later">
                <Ionicons name="add" size={20} color={colors.primary} />
            </Pressable>
        </View>
    );
}

function Presets({ value, onPick }: { value: number; onPick: (m: number) => void }) {
    return (
        <View style={s.presets}>
            {[8 * 60, 12 * 60, 17 * 60, 20 * 60].map(m => (
                <Pressable key={m} onPress={() => onPick(m)} style={[s.preset, value === m && s.chipOn]}>
                    <Text style={[s.presetText, value === m && s.chipTextOn]}>{formatMinutes(m)}</Text>
                </Pressable>
            ))}
        </View>
    );
}

// ── Publish later ───────────────────────────────────────────────────────────

export function PublishLaterSheet({ visible, onClose, locationId, weekStart, weekLabel, draftCount, onScheduled }: {
    visible: boolean;
    onClose: () => void;
    locationId: number;
    weekStart: string;
    weekLabel: string;
    draftCount: number;
    onScheduled: (label: string) => void;
}) {
    const days = useMemo(() => dayOptions(new Date(), 14), [visible]);
    const [day, setDay] = useState(days[0].iso);
    const [minutes, setMinutes] = useState(17 * 60);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    useEffect(() => { if (visible) { setDay(days[days.length > 1 ? 1 : 0].iso); setError(null); } }, [visible]);

    const save = async () => {
        setSaving(true);
        setError(null);
        try {
            const res = await ShiftsAPI.schedulePublish(locationId, weekStart, publishAtValue(day, minutes));
            onScheduled(res.data.publish_at_label);
        } catch (e: any) {
            setError(apiMessage(e, 'Could not schedule the publish'));
        } finally {
            setSaving(false);
        }
    };

    return (
        <Sheet visible={visible} title="Publish later" onClose={onClose}>
            <Text style={s.lead}>
                {draftCount} draft shift{draftCount === 1 ? '' : 's'} for {weekLabel} will publish by themselves, and
                staff are notified then. Drafts you add before that time are included.
            </Text>
            <Text style={s.label}>Day</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={s.dayRow}>
                {days.map(d => (
                    <Pressable key={d.iso} onPress={() => setDay(d.iso)} style={[s.dayChip, day === d.iso && s.chipOn]}>
                        <Text style={[s.dayTop, day === d.iso && s.chipTextOn]}>{d.top}</Text>
                        <Text style={[s.dayBottom, day === d.iso && s.chipTextOn]}>{d.bottom}</Text>
                    </Pressable>
                ))}
            </ScrollView>
            <Text style={s.label}>Time (store time)</Text>
            <TimeStepper minutes={minutes} onChange={setMinutes} />
            <Presets value={minutes} onPick={setMinutes} />
            {error && <Text style={s.error}>{error}</Text>}
            <Pressable style={[s.primary, saving && { opacity: 0.6 }]} onPress={save} disabled={saving}>
                {saving ? <ActivityIndicator color="#fff" /> : (
                    <>
                        <Ionicons name="time-outline" size={17} color="#fff" />
                        <Text style={s.primaryText}>Schedule publish</Text>
                    </>
                )}
            </Pressable>
        </Sheet>
    );
}

// ── Auto-schedule ───────────────────────────────────────────────────────────

export function AutoScheduleSheet({ visible, onClose, locationId, locationName, onSaved }: {
    visible: boolean;
    onClose: () => void;
    locationId: number;
    locationName: string;
    onSaved: (settings: AutoScheduleSettings) => void;
}) {
    const [settings, setSettings] = useState<AutoScheduleSettings | null>(null);
    const [enabled, setEnabled] = useState(false);
    const [weekday, setWeekday] = useState(3);
    const [minutes, setMinutes] = useState(17 * 60);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        if (!visible) return;
        setError(null);
        ShiftsAPI.autoSchedule(locationId).then(res => {
            setSettings(res.data);
            setEnabled(res.data.enabled);
            setWeekday(res.data.weekday);
            setMinutes(fromHHMM(res.data.time));
        }).catch(e => setError(apiMessage(e, 'Could not load auto-schedule')));
    }, [visible, locationId]);

    const save = async () => {
        setSaving(true);
        setError(null);
        try {
            const res = await ShiftsAPI.setAutoSchedule({ location_id: locationId, enabled, weekday, time: toHHMM(minutes) });
            setSettings(res.data);
            onSaved(res.data);
        } catch (e: any) {
            setError(apiMessage(e, 'Could not save auto-schedule'));
        } finally {
            setSaving(false);
        }
    };

    return (
        <Sheet visible={visible} title={`Auto-schedule · ${locationName}`} onClose={onClose}>
            {!settings && !error ? <ActivityIndicator color={colors.primary} style={{ marginVertical: 24 }} /> : (
                <>
                    <View style={s.switchRow}>
                        <View style={{ flex: 1 }}>
                            <Text style={s.switchTitle}>Publish next week automatically</Text>
                            <Text style={s.hint}>Only for this store. Off until you turn it on.</Text>
                        </View>
                        <Switch value={enabled} onValueChange={setEnabled}
                                trackColor={{ true: colors.primary, false: '#D8D8E0' }} />
                    </View>

                    <View style={[s.how, !enabled && { opacity: 0.5 }]}>
                        <Text style={s.howLine}>• Next week has no shifts → this week is copied with the same people.</Text>
                        <Text style={s.howLine}>• Anyone who can't work (time off, availability) is left off; that shift stays open.</Text>
                        <Text style={s.howLine}>• Next week already has shifts → those are published as they are.</Text>
                        <Text style={s.howLine}>• Staff get the usual notice; managers get a summary.</Text>
                    </View>

                    <View pointerEvents={enabled ? 'auto' : 'none'} style={!enabled && { opacity: 0.4 }}>
                        <Text style={s.label}>Every</Text>
                        <View style={s.weekdays}>
                            {WEEKDAYS_SHORT.map((w, i) => (
                                <Pressable key={w} onPress={() => setWeekday(i)} style={[s.weekday, weekday === i && s.chipOn]}
                                           accessibilityLabel={WEEKDAYS[i]}>
                                    <Text style={[s.weekdayText, weekday === i && s.chipTextOn]}>{w}</Text>
                                </Pressable>
                            ))}
                        </View>
                        <Text style={s.label}>At (store time{settings ? `, ${settings.timezone}` : ''})</Text>
                        <TimeStepper minutes={minutes} onChange={setMinutes} />
                        <Presets value={minutes} onPick={setMinutes} />
                    </View>

                    {settings?.enabled && settings.next_run_label && (
                        <Text style={s.next}>
                            Next: {settings.next_run_label} publishes the week of {shortDate(settings.next_week_start)}.
                        </Text>
                    )}
                    {settings?.last_run && (
                        <Text style={s.hint}>
                            Last run {settings.last_run.publish_at_label}: {settings.last_run.status === 'done'
                                ? `${settings.last_run.result?.published ?? 0} shifts published`
                                : settings.last_run.result?.reason ?? 'nothing published'}
                        </Text>
                    )}
                    {error && <Text style={s.error}>{error}</Text>}
                    <Pressable style={[s.primary, saving && { opacity: 0.6 }]} onPress={save} disabled={saving}>
                        {saving ? <ActivityIndicator color="#fff" /> : <Text style={s.primaryText}>Save</Text>}
                    </Pressable>
                </>
            )}
        </Sheet>
    );
}

const s = StyleSheet.create({
    backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.35)' },
    sheet: {
        backgroundColor: '#fff', borderTopLeftRadius: 20, borderTopRightRadius: 20,
        paddingHorizontal: 20, paddingTop: 16, paddingBottom: 32,
    },
    header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 },
    title: { fontSize: 18, fontWeight: '800', color: colors.text, flex: 1, marginRight: 8 },
    lead: { fontSize: 14, color: colors.gray, lineHeight: 20, marginBottom: 6 },
    label: { fontSize: 12, fontWeight: '700', color: colors.gray, textTransform: 'uppercase', marginTop: 14, marginBottom: 8 },
    dayRow: { gap: 8, paddingRight: 8 },
    dayChip: {
        minWidth: 70, paddingVertical: 8, paddingHorizontal: 10, borderRadius: 12,
        borderWidth: 1.5, borderColor: colors.inputBorder, alignItems: 'center',
    },
    dayTop: { fontSize: 13, fontWeight: '700', color: colors.text },
    dayBottom: { fontSize: 12, color: colors.gray, marginTop: 2 },
    chipOn: { backgroundColor: colors.primary, borderColor: colors.primary },
    chipTextOn: { color: '#fff' },
    stepper: {
        flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between',
        borderWidth: 1.5, borderColor: colors.inputBorder, borderRadius: 14, padding: 6,
    },
    stepBtn: { width: 44, height: 44, borderRadius: 10, backgroundColor: colors.subtleAccent, alignItems: 'center', justifyContent: 'center' },
    stepValue: { fontSize: 22, fontWeight: '800', color: colors.text },
    presets: { flexDirection: 'row', gap: 8, marginTop: 10 },
    preset: { flex: 1, paddingVertical: 8, borderRadius: 999, borderWidth: 1.5, borderColor: colors.inputBorder, alignItems: 'center' },
    presetText: { fontSize: 12, fontWeight: '700', color: colors.text },
    switchRow: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingVertical: 6 },
    switchTitle: { fontSize: 15, fontWeight: '700', color: colors.text },
    hint: { fontSize: 12, color: colors.gray, marginTop: 4 },
    how: { backgroundColor: colors.subtleCard, borderRadius: 12, padding: 12, marginTop: 10, gap: 4 },
    howLine: { fontSize: 13, color: colors.text, lineHeight: 18 },
    weekdays: { flexDirection: 'row', gap: 6 },
    weekday: { flex: 1, paddingVertical: 9, borderRadius: 10, borderWidth: 1.5, borderColor: colors.inputBorder, alignItems: 'center' },
    weekdayText: { fontSize: 12, fontWeight: '700', color: colors.text },
    next: { fontSize: 13, fontWeight: '600', color: colors.primary, marginTop: 14 },
    error: { fontSize: 13, color: colors.error, marginTop: 12 },
    primary: {
        flexDirection: 'row', gap: 8, alignItems: 'center', justifyContent: 'center',
        backgroundColor: colors.primary, borderRadius: 999, paddingVertical: 14, marginTop: 18,
    },
    primaryText: { fontSize: 15, fontWeight: '800', color: '#fff' },
});
