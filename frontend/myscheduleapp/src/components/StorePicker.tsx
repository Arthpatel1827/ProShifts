// A store switcher: the selected store in a pill, the company's stores in a sheet.
// Same look as the Home screen's picker. Hidden when there is only one store.
import React, { useState } from 'react';
import { FlatList, Modal, Pressable, StyleSheet, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { colors } from '../theme/colors';

export type StoreOption = { id: number; name: string };

export default function StorePicker({
    stores, selectedId, onSelect,
}: {
    stores: StoreOption[];
    selectedId: number | null;
    onSelect: (id: number) => void;
}) {
    const [open, setOpen] = useState(false);
    if (stores.length < 2) return null;
    const current = stores.find(s => s.id === selectedId);
    return (
        <>
            <Pressable style={styles.pill} onPress={() => setOpen(true)} accessibilityLabel="Switch store">
                <Ionicons name="location-outline" size={14} color={colors.primary} />
                <Text style={styles.pillText} numberOfLines={1}>{current?.name ?? 'Select store'}</Text>
                <Ionicons name="chevron-down" size={14} color={colors.gray} />
            </Pressable>
            <Modal visible={open} transparent animationType="fade" onRequestClose={() => setOpen(false)}>
                <Pressable style={styles.backdrop} onPress={() => setOpen(false)}><View /></Pressable>
                <View style={styles.sheet}>
                    <View style={styles.sheetHeader}>
                        <Text style={styles.sheetTitle}>Select store</Text>
                        <Pressable onPress={() => setOpen(false)} hitSlop={8}>
                            <Ionicons name="close" size={20} color={colors.gray} />
                        </Pressable>
                    </View>
                    <FlatList
                        data={stores}
                        keyExtractor={s => String(s.id)}
                        ItemSeparatorComponent={() => <View style={styles.sep} />}
                        renderItem={({ item }) => {
                            const active = item.id === selectedId;
                            return (
                                <Pressable
                                    onPress={() => { onSelect(item.id); setOpen(false); }}
                                    style={({ pressed }) => [styles.row, pressed && { backgroundColor: '#F7F7F7' }]}
                                >
                                    <Text style={[styles.rowText, active && { color: colors.primary, fontWeight: '700' }]}>
                                        {item.name}
                                    </Text>
                                    {active && <Ionicons name="checkmark" size={18} color={colors.primary} />}
                                </Pressable>
                            );
                        }}
                    />
                </View>
            </Modal>
        </>
    );
}

const styles = StyleSheet.create({
    pill: {
        flexDirection: 'row', alignItems: 'center', gap: 5, maxWidth: 150,
        paddingHorizontal: 9, paddingVertical: 7, borderRadius: 999,
        backgroundColor: '#fff', borderWidth: 1, borderColor: '#EFEFEF', marginRight: 8,
    },
    pillText: { fontSize: 12, color: colors.text, fontWeight: '600', flexShrink: 1 },
    backdrop: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: 'rgba(0,0,0,0.15)' },
    sheet: {
        position: 'absolute', left: 16, right: 16, top: 110, borderRadius: 14,
        backgroundColor: colors.background, borderWidth: 1, borderColor: '#00000010', padding: 10,
        shadowColor: '#000', shadowOpacity: 0.1, shadowRadius: 12, elevation: 4,
    },
    sheetHeader: { paddingHorizontal: 4, paddingVertical: 6, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
    sheetTitle: { color: colors.text, fontWeight: '700' },
    sep: { height: 1, backgroundColor: colors.inputBorder, opacity: 0.7 },
    row: { paddingVertical: 10, paddingHorizontal: 8, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
    rowText: { color: colors.text, fontSize: 14 },
});
