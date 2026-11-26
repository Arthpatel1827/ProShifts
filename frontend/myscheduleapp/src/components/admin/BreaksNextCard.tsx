// "Breaks next" on the manager dashboard: who at this store should go on break first.
// A suggestion only (GET /admin/analytics/breaks, backend/services/break_suggestion_service.py).
// Refreshes every minute while the dashboard is open.
import React, { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { AnalyticsAPI } from '../../api/api';
import { colors } from '../../theme/colors';

export type BreakRow = {
    user_id: number;
    name: string;
    role?: string | null;
    status: 'overdue' | 'due_soon' | 'later' | 'on_break';
    due_at: string;
    minutes?: number;
    reason: string;
};

const PILL: Record<BreakRow['status'], { color: string; text: (r: BreakRow) => string }> = {
    overdue:  { color: colors.error,   text: () => 'Overdue' },
    due_soon: { color: colors.warning, text: r => (r.minutes != null && r.minutes > 0 ? `In ${r.minutes} min` : 'Now') },
    later:    { color: colors.gray,    text: r => `By ${r.due_at}` },
    on_break: { color: colors.success, text: r => `Back ${r.due_at}` },
};

/** First 4 rows; the order already comes from the server (overdue, due soon, later, on break). */
export function visibleRows(rows: BreakRow[], expanded: boolean) {
    return expanded ? rows : rows.slice(0, 4);
}

export default function BreaksNextCard({ locationId }: { locationId: number | null }) {
    const [rows, setRows] = useState<BreakRow[] | null>(null);
    const [failed, setFailed] = useState(false);
    const [expanded, setExpanded] = useState(false);

    const load = useCallback(async () => {
        if (!locationId) return;
        try {
            const { data } = await AnalyticsAPI.breaks(locationId);
            setRows(data?.people ?? []);
            setFailed(false);
        } catch {
            setFailed(true);
        }
    }, [locationId]);

    useEffect(() => {
        setRows(null);
        load();
        const t = setInterval(load, 60_000);
        return () => clearInterval(t);
    }, [load]);

    if (!locationId) return null;
    const list = rows ?? [];

    return (
        <View style={styles.card}>
            <View style={styles.header}>
                <Ionicons name="cafe-outline" size={16} color={colors.primary} />
                <Text style={styles.title}>Breaks next</Text>
                {list.some(r => r.status === 'overdue') && (
                    <Text style={[styles.pill, { color: colors.error, backgroundColor: colors.error + '18' }]}>
                        {list.filter(r => r.status === 'overdue').length} overdue
                    </Text>
                )}
            </View>
            {rows === null && !failed ? (
                <ActivityIndicator color={colors.primary} style={{ marginVertical: 10 }} />
            ) : failed && rows === null ? (
                <Text style={styles.empty}>Couldn't load breaks. Pull to refresh.</Text>
            ) : list.length === 0 ? (
                <Text style={styles.empty}>Nobody on the clock needs a break right now.</Text>
            ) : (
                <>
                    {visibleRows(list, expanded).map(r => {
                        const pill = PILL[r.status];
                        return (
                            <View key={r.user_id} style={styles.row}>
                                <View style={[styles.avatar, r.status === 'on_break' && { opacity: 0.6 }]}>
                                    <Text style={styles.avatarText}>
                                        {r.name.split(' ').map(w => w[0]).join('').slice(0, 2).toUpperCase()}
                                    </Text>
                                </View>
                                <View style={{ flex: 1, minWidth: 0 }}>
                                    <Text style={styles.name} numberOfLines={1}>{r.name}</Text>
                                    <Text style={styles.reason} numberOfLines={1}>{r.reason}</Text>
                                </View>
                                <Text style={[styles.pill, { color: pill.color, backgroundColor: pill.color + '18' }]}>
                                    {pill.text(r)}
                                </Text>
                            </View>
                        );
                    })}
                    {list.length > 4 && (
                        <Pressable onPress={() => setExpanded(e => !e)} hitSlop={8}>
                            <Text style={styles.more}>{expanded ? 'Show less' : `Show all ${list.length}`}</Text>
                        </Pressable>
                    )}
                </>
            )}
        </View>
    );
}

const styles = StyleSheet.create({
    card: {
        backgroundColor: '#fff', borderRadius: 16, padding: 14, marginBottom: 12,
        borderWidth: 1, borderColor: '#EFEFEF',
    },
    header: { flexDirection: 'row', alignItems: 'center', gap: 6, marginBottom: 4 },
    title: { fontSize: 14, fontWeight: '700', color: colors.text, flex: 1 },
    row: {
        flexDirection: 'row', alignItems: 'center', gap: 10, paddingVertical: 8,
        borderTopWidth: 1, borderTopColor: '#F5F5F5',
    },
    avatar: {
        width: 32, height: 32, borderRadius: 16, backgroundColor: colors.primary + '18',
        alignItems: 'center', justifyContent: 'center',
    },
    avatarText: { fontSize: 12, fontWeight: '700', color: colors.primary },
    name: { fontSize: 13, fontWeight: '600', color: colors.text },
    reason: { fontSize: 11, color: colors.gray, marginTop: 1 },
    pill: {
        fontSize: 11, fontWeight: '700', paddingHorizontal: 8, paddingVertical: 3,
        borderRadius: 999, overflow: 'hidden',
    },
    empty: { fontSize: 12, color: colors.gray, paddingVertical: 8 },
    more: { fontSize: 12, fontWeight: '600', color: colors.primary, textAlign: 'center', paddingTop: 8 },
});
