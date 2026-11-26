// src/screens/admin/InviteStaffScreen.tsx
import React, { useContext, useEffect, useMemo, useState } from 'react';
import {
    View,
    Text,
    TextInput,
    StyleSheet,
    Pressable,
    ScrollView,
    ActivityIndicator,
    Alert,
    Modal,
    FlatList,
    KeyboardAvoidingView,
    Platform,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Ionicons }     from '@expo/vector-icons';
import { useQuery, useMutation } from '@apollo/client/react';
import { inviteOutcome } from '../../utils/inviteOutcome';
import { colors }       from '../../theme/colors';
import {
    LOCATION_ROLES_QUERY,
    MY_LOCATIONS_QUERY,
    SEND_ONBOARDING_INVITE_MUTATION,
} from '../../graphql/operations';
import { AuthContext } from '../../context/AuthContext';
import { invitableRoles, roleLevel } from '../../utils/roles';

// ── Types ─────────────────────────────────────────────────────────────────────

type Location = { id: number; name: string };
type MyLocationsQueryData = { myLocations: Location[] };
type RoleOption = { id: number; name: string };
type LocationRolesData = { locationRoles: RoleOption[] };
const NEW_ROLE = '__new__';
type SendInviteData = {
    sendOnboardingInvite: { inviteId: number; email: string; emailSent: boolean; tempPassword: string | null };
};
type SendInviteVars = {
    email:      string;
    locationId: number;
    position?:  string | null;
};

// ── Component ─────────────────────────────────────────────────────────────────

export default function InviteStaffScreen({ navigation }: any) {
    const [email,            setEmail]            = useState('');
    const [position,         setPosition]         = useState('Staff');
    const [selectedLocation, setSelectedLocation] = useState<Location | null>(null);
    const [modalOpen,        setModalOpen]        = useState(false);
    const [submitting,       setSubmitting]       = useState(false);
    const [rolePickerOpen,   setRolePickerOpen]   = useState(false);
    const [typingNewRole,    setTypingNewRole]    = useState(false);
    const { user } = useContext(AuthContext);

    const { data, loading } = useQuery<MyLocationsQueryData>(MY_LOCATIONS_QUERY);

    // The selected store's roles, highest level first; Owner/General Manager only for an Owner.
    const { data: rolesData } = useQuery<LocationRolesData>(LOCATION_ROLES_QUERY, {
        variables: { locationId: selectedLocation?.id },
        skip: !selectedLocation,
        fetchPolicy: 'cache-and-network',
    });
    const roleOptions = useMemo(
        () => invitableRoles(rolesData?.locationRoles ?? [], user?.role?.name)
            .slice()
            .sort((a, b) => roleLevel(b.name) - roleLevel(a.name) || a.name.localeCompare(b.name)),
        [rolesData, user?.role?.name],
    );

    useEffect(() => {
        if (data?.myLocations?.length && !selectedLocation) {
            setSelectedLocation(data.myLocations[0]);
        }
    }, [data]);

    const [sendInvite] = useMutation<SendInviteData, SendInviteVars>(
        SEND_ONBOARDING_INVITE_MUTATION
    );

    const handleSendInvite = async () => {
        if (!email.trim()) {
            Alert.alert('Missing email', 'Please enter the employee email.');
            return;
        }
        if (!selectedLocation) {
            Alert.alert('Missing location', 'Please select a location.');
            return;
        }
        if (!position.trim()) {
            Alert.alert('Missing role', 'Choose a role, or type the name of the new role.');
            return;
        }

        setSubmitting(true);
        try {
            const { data } = await sendInvite({
                variables: {
                    email:      email.trim().toLowerCase(),
                    locationId: selectedLocation.id,
                    position:   position.trim() || null,
                },
            });
            const result = data?.sendOnboardingInvite;
            const { title, body } = inviteOutcome(email.trim(), result);
            Alert.alert(title, body, [{ text: 'OK', onPress: () => navigation.goBack() }]);
            setEmail('');
            setPosition('Staff');
            setTypingNewRole(false);
        } catch (err: any) {
            const message =
                err?.graphQLErrors?.[0]?.message ||
                err?.message ||
                'Failed to send invite.';
            Alert.alert('Error', message);
        } finally {
            setSubmitting(false);
        }
    };

    const locations = data?.myLocations ?? [];

    // ── Render ────────────────────────────────────────────────────────────────
    return (
        <SafeAreaView style={styles.safe}>

            {/* ── Header ── */}
            <View style={styles.header}>
                <Pressable
                    onPress={() => navigation.goBack()}
                    style={styles.backBtn}
                >
                    <Ionicons name="arrow-back" size={22} color={colors.text} />
                </Pressable>
                <Text style={styles.headerTitle}>Invite Staff</Text>
                <View style={{ width: 36 }} />
            </View>

            <KeyboardAvoidingView
                style={{ flex: 1 }}
                behavior={Platform.OS === 'ios' ? 'padding' : undefined}
            >
                <ScrollView
                    contentContainerStyle={styles.content}
                    keyboardShouldPersistTaps="handled"
                    showsVerticalScrollIndicator={false}
                >
                    {/* ── Intro banner ── */}
                    <View style={styles.infoBanner}>
                        <Ionicons name="mail-outline" size={20} color={colors.primary} />
                        <Text style={styles.infoText}>
                            The staff member will receive an email with a temporary password
                            and can log in immediately.
                        </Text>
                    </View>

                    {/* ── Form card ── */}
                    <View style={styles.card}>
                        <Text style={styles.cardTitle}>Employee details</Text>

                        <Text style={styles.label}>Email address</Text>
                        <TextInput
                            value={email}
                            onChangeText={setEmail}
                            placeholder="employee@company.com"
                            placeholderTextColor={colors.gray}
                            autoCapitalize="none"
                            keyboardType="email-address"
                            autoCorrect={false}
                            style={styles.input}
                            returnKeyType="next"
                        />

                        <Text style={[styles.label, { marginTop: 4 }]}>Role</Text>
                        <Pressable
                            style={[styles.input, styles.roleField]}
                            onPress={() => setRolePickerOpen(true)}
                            accessibilityLabel="Choose role"
                        >
                            <Text style={{ color: colors.text, fontSize: 14, flex: 1 }}>
                                {typingNewRole ? 'New role…' : (position || 'Choose a role')}
                            </Text>
                            <Ionicons name="chevron-down" size={16} color={colors.gray} />
                        </Pressable>
                        {typingNewRole && (
                            <TextInput
                                value={position}
                                onChangeText={setPosition}
                                placeholder="New role name, e.g. Host"
                                placeholderTextColor={colors.gray}
                                style={styles.input}
                                autoFocus
                                maxLength={50}
                                returnKeyType="done"
                            />
                        )}
                    </View>

                    {/* ── Location card ── */}
                    <View style={styles.card}>
                        <Text style={styles.cardTitle}>Assign to location</Text>

                        {loading ? (
                            <ActivityIndicator color={colors.primary} />
                        ) : locations.length === 0 ? (
                            <Text style={styles.noLocText}>No locations found.</Text>
                        ) : locations.length === 1 ? (
                            /* Single location — just show it, no picker needed */
                            <View style={styles.singleLocation}>
                                <Ionicons name="location-outline" size={16} color={colors.primary} />
                                <Text style={styles.singleLocationText}>
                                    {locations[0].name}
                                </Text>
                                <View style={styles.defaultBadge}>
                                    <Text style={styles.defaultBadgeText}>Default</Text>
                                </View>
                            </View>
                        ) : (
                            /* Multiple locations — show picker */
                            <Pressable
                                style={styles.locationPicker}
                                onPress={() => setModalOpen(true)}
                            >
                                <Ionicons name="location-outline" size={16} color={colors.primary} />
                                <Text style={styles.locationPickerText}>
                                    {selectedLocation?.name ?? 'Select location'}
                                </Text>
                                <Ionicons
                                    name="chevron-down"
                                    size={16}
                                    color={colors.gray}
                                    style={{ marginLeft: 'auto' }}
                                />
                            </Pressable>
                        )}
                    </View>

                    {/* ── Send button ── */}
                    <Pressable
                        style={[
                            styles.sendBtn,
                            (submitting || !selectedLocation || !email.trim()) && { opacity: 0.5 },
                        ]}
                        onPress={handleSendInvite}
                        disabled={submitting || !selectedLocation || !email.trim()}
                    >
                        {submitting ? (
                            <ActivityIndicator color="#fff" />
                        ) : (
                            <>
                                <Ionicons name="send-outline" size={18} color="#fff" />
                                <Text style={styles.sendBtnText}>Send Invite</Text>
                            </>
                        )}
                    </Pressable>

                    <Text style={styles.footerNote}>
                        Pick one of this store's roles, or choose "New role…" to add one.
                        You can change their role from Team &amp; Roles later.
                    </Text>
                </ScrollView>
            </KeyboardAvoidingView>

            {/* ── Role picker ── */}
            <Modal visible={rolePickerOpen} transparent animationType="fade" onRequestClose={() => setRolePickerOpen(false)}>
                <Pressable style={styles.modalBackdrop} onPress={() => setRolePickerOpen(false)}>
                    <View style={styles.modalSheet}>
                        <Text style={styles.modalTitle}>Role at {selectedLocation?.name ?? 'this store'}</Text>
                        <FlatList
                            data={[...roleOptions, { id: -1, name: NEW_ROLE }]}
                            keyExtractor={item => String(item.id)}
                            renderItem={({ item }) => {
                                const isNew = item.name === NEW_ROLE;
                                const active = isNew ? typingNewRole : (!typingNewRole && item.name === position);
                                return (
                                    <Pressable
                                        style={styles.roleRow}
                                        onPress={() => {
                                            if (isNew) { setTypingNewRole(true); setPosition(''); }
                                            else { setTypingNewRole(false); setPosition(item.name); }
                                            setRolePickerOpen(false);
                                        }}
                                    >
                                        <Text style={[styles.roleRowText, active && { color: colors.primary, fontWeight: '700' }]}>
                                            {isNew ? '+ New role…' : item.name}
                                        </Text>
                                        {active && <Ionicons name="checkmark" size={18} color={colors.primary} />}
                                    </Pressable>
                                );
                            }}
                        />
                    </View>
                </Pressable>
            </Modal>

            {/* ── Location picker modal ── */}
            <Modal visible={modalOpen} transparent animationType="fade">
                <Pressable
                    style={styles.modalBackdrop}
                    onPress={() => setModalOpen(false)}
                >
                    <View style={styles.modalSheet}>
                        <Text style={styles.modalTitle}>Select location</Text>
                        <FlatList
                            data={locations}
                            keyExtractor={item => String(item.id)}
                            renderItem={({ item }) => (
                                <Pressable
                                    style={[
                                        styles.modalRow,
                                        selectedLocation?.id === item.id && styles.modalRowActive,
                                    ]}
                                    onPress={() => {
                                        setSelectedLocation(item);
                                        setModalOpen(false);
                                    }}
                                >
                                    <Text style={[
                                        styles.modalRowText,
                                        selectedLocation?.id === item.id && { color: colors.primary, fontWeight: '700' },
                                    ]}>
                                        {item.name}
                                    </Text>
                                    {selectedLocation?.id === item.id && (
                                        <Ionicons name="checkmark" size={18} color={colors.primary} />
                                    )}
                                </Pressable>
                            )}
                            ItemSeparatorComponent={() => (
                                <View style={{ height: 1, backgroundColor: '#F0F0F0' }} />
                            )}
                        />
                    </View>
                </Pressable>
            </Modal>
        </SafeAreaView>
    );
}

// ── Styles ────────────────────────────────────────────────────────────────────

const styles = StyleSheet.create({
    safe:    { flex: 1, backgroundColor: '#F8F8FC' },
    content: { padding: 16, paddingBottom: 40 },

    header: {
        flexDirection:     'row',
        alignItems:        'center',
        paddingHorizontal: 16,
        paddingVertical:   12,
        backgroundColor:   '#fff',
        borderBottomWidth: 1,
        borderBottomColor: '#F0F0F0',
    },
    backBtn:     { padding: 4, marginRight: 8 },
    headerTitle: {
        flex:       1,
        fontSize:   18,
        fontWeight: '700',
        color:      colors.text,
        textAlign:  'center',
    },

    infoBanner: {
        flexDirection:   'row',
        alignItems:      'flex-start',
        gap:             10,
        backgroundColor: colors.subtleAccent,
        borderRadius:    12,
        padding:         12,
        marginBottom:    16,
        borderWidth:     1,
        borderColor:     colors.primary + '20',
    },
    infoText: {
        flex:       1,
        fontSize:   13,
        color:      colors.text,
        lineHeight: 20,
    },

    card: {
        backgroundColor: '#fff',
        borderRadius:    16,
        padding:         16,
        marginBottom:    12,
        borderWidth:     1,
        borderColor:     '#EFEFEF',
        shadowColor:     '#000',
        shadowOpacity:   0.03,
        shadowRadius:    4,
        elevation:       1,
    },
    cardTitle: {
        fontSize:     15,
        fontWeight:   '700',
        color:        colors.text,
        marginBottom: 14,
    },

    label: {
        fontSize:     13,
        fontWeight:   '600',
        color:        colors.text,
        marginBottom: 6,
    },
    optional: {
        fontWeight: '400',
        color:      colors.gray,
    },

    roleField: { flexDirection: 'row', alignItems: 'center' },
    roleRow: {
        paddingVertical: 12, paddingHorizontal: 6, flexDirection: 'row',
        alignItems: 'center', justifyContent: 'space-between',
    },
    roleRowText: { fontSize: 14, color: colors.text },

    input: {
        borderWidth:       1,
        borderColor:       colors.inputBorder,
        borderRadius:      10,
        paddingHorizontal: 12,
        paddingVertical:   10,
        fontSize:          14,
        color:             colors.text,
        backgroundColor:   '#FAFAFA',
        marginBottom:      12,
    },

    // Single location
    singleLocation: {
        flexDirection:   'row',
        alignItems:      'center',
        gap:             8,
        backgroundColor: colors.subtleAccent,
        borderRadius:    10,
        padding:         12,
    },
    singleLocationText: {
        flex:       1,
        fontSize:   14,
        fontWeight: '600',
        color:      colors.text,
    },
    defaultBadge: {
        paddingHorizontal: 8,
        paddingVertical:   2,
        borderRadius:      999,
        backgroundColor:   colors.primary + '20',
    },
    defaultBadgeText: {
        fontSize:   11,
        color:      colors.primary,
        fontWeight: '700',
    },
    noLocText: { fontSize: 13, color: colors.gray },

    // Multi-location picker
    locationPicker: {
        flexDirection:   'row',
        alignItems:      'center',
        gap:             8,
        borderWidth:     1,
        borderColor:     colors.inputBorder,
        borderRadius:    10,
        paddingHorizontal: 12,
        paddingVertical:   12,
        backgroundColor: '#FAFAFA',
    },
    locationPickerText: {
        flex:       1,
        fontSize:   14,
        fontWeight: '600',
        color:      colors.text,
    },

    // Send button
    sendBtn: {
        flexDirection:   'row',
        alignItems:      'center',
        justifyContent:  'center',
        gap:             8,
        backgroundColor: colors.primary,
        borderRadius:    999,
        paddingVertical: 14,
        marginTop:       4,
        shadowColor:     colors.primary,
        shadowOpacity:   0.25,
        shadowRadius:    8,
        elevation:       4,
    },
    sendBtnText: {
        color:      '#fff',
        fontWeight: '700',
        fontSize:   15,
    },

    footerNote: {
        fontSize:   12,
        color:      colors.gray,
        textAlign:  'center',
        marginTop:  16,
        lineHeight: 18,
        paddingHorizontal: 8,
    },

    // Modal
    modalBackdrop: {
        flex:            1,
        justifyContent:  'center',
        padding:         24,
        backgroundColor: 'rgba(0,0,0,0.4)',
    },
    modalSheet: {
        backgroundColor: '#fff',
        borderRadius:    16,
        paddingVertical: 8,
        maxHeight:       320,
    },
    modalTitle: {
        fontSize:          14,
        fontWeight:        '700',
        color:             colors.gray,
        paddingHorizontal: 16,
        paddingVertical:   10,
        textTransform:     'uppercase',
        letterSpacing:     0.6,
    },
    modalRow: {
        flexDirection:     'row',
        alignItems:        'center',
        justifyContent:    'space-between',
        paddingHorizontal: 16,
        paddingVertical:   14,
    },
    modalRowActive:  { backgroundColor: colors.subtleAccent },
    modalRowText:    { fontSize: 15, color: colors.text },
});