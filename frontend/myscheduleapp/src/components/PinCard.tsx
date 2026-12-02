// Profile → Clock-in PIN: the person's own PIN, hidden until they tap Show (hides again after
// 10 seconds), and the way to create or change it. Only the signed-in person can fetch it.
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { Ionicons } from '@expo/vector-icons';
import { KioskAPI } from '../api/api';
import { colors } from '../theme/colors';

import { pinCardText, PinStatus as Status } from '../utils/pinCardText';
export const REVEAL_MS = 10_000;

export default function PinCard({ onChange }: { onChange: () => void }) {
    const [status, setStatus] = useState<Status | null>(null);
    const [pin, setPin] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const hideTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

    const hide = useCallback(() => { clearTimeout(hideTimer.current); setPin(null); }, []);
    const load = useCallback(() => {
        KioskAPI.pinStatus().then(({ data }) => setStatus(data)).catch(() => setStatus({ is_set: false, set_at: null }));
    }, []);
    // Reload when coming back from Change PIN; never keep a revealed PIN on screen.
    useFocusEffect(useCallback(() => { load(); return hide; }, [load, hide]));
    useEffect(() => hide, [hide]);

    const show = async () => {
        setError(null);
        setLoading(true);
        try {
            const { data } = await KioskAPI.revealPin();
            setPin(data.pin);
            clearTimeout(hideTimer.current);
            hideTimer.current = setTimeout(() => setPin(null), REVEAL_MS);
        } catch (e: any) {
            setError(e?.response?.status === 429 ? 'Too many tries. Try again later.'
                : e?.response?.data?.error ?? "Couldn't show your PIN.");
        } finally {
            setLoading(false);
        }
    };

    const text = pinCardText(status);
    const showable = !!status?.is_set && status.can_show !== false;
    return (
        <View style={styles.card}>
            <View style={styles.head}>
                <Ionicons name="keypad-outline" size={20} color={colors.primary} />
                <Text style={styles.title}>Clock-in PIN</Text>
            </View>
            {showable && (
                <View style={styles.pinRow}>
                    <Text style={styles.pin} accessibilityLabel={pin ? `Your PIN is ${pin.split('').join(' ')}` : 'PIN hidden'}>
                        {pin ? pin.split('').join(' ') : '• • • •'}
                    </Text>
                    <Pressable onPress={pin ? hide : show} hitSlop={8} style={styles.showBtn} disabled={loading}
                        accessibilityRole="button" accessibilityLabel={pin ? 'Hide PIN' : 'Show PIN'}>
                        {loading ? <ActivityIndicator size="small" color={colors.primary} /> : (
                            <>
                                <Ionicons name={pin ? 'eye-off-outline' : 'eye-outline'} size={16} color={colors.primary} />
                                <Text style={styles.showText}>{pin ? 'Hide' : 'Show'}</Text>
                            </>
                        )}
                    </Pressable>
                </View>
            )}
            <Text style={styles.sub}>{pin ? 'Hides again in 10 seconds.' : text.subtitle}</Text>
            {error && <Text style={styles.error}>{error}</Text>}
            <Pressable style={styles.changeBtn} onPress={() => { hide(); onChange(); }} accessibilityRole="button">
                <Text style={styles.changeText}>{text.action}</Text>
            </Pressable>
        </View>
    );
}

const styles = StyleSheet.create({
    card: { backgroundColor: '#fff', borderRadius: 16, padding: 16, marginBottom: 12, borderWidth: 1, borderColor: '#EFEFEF' },
    head: { flexDirection: 'row', alignItems: 'center', gap: 8 },
    title: { fontSize: 15, fontWeight: '700', color: colors.text },
    pinRow: {
        flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginTop: 12,
        backgroundColor: '#F7F7FA', borderRadius: 12, paddingHorizontal: 14, paddingVertical: 10,
    },
    pin: { fontSize: 24, fontWeight: '700', letterSpacing: 4, color: colors.text },
    showBtn: { flexDirection: 'row', alignItems: 'center', gap: 4, minWidth: 56, justifyContent: 'flex-end' },
    showText: { fontSize: 13, fontWeight: '600', color: colors.primary },
    sub: { fontSize: 12, color: colors.gray, marginTop: 8 },
    error: { fontSize: 12, color: colors.error, marginTop: 6 },
    changeBtn: { marginTop: 12, borderWidth: 1, borderColor: colors.inputBorder, borderRadius: 10, paddingVertical: 10, alignItems: 'center' },
    changeText: { fontSize: 14, fontWeight: '600', color: colors.text },
});
