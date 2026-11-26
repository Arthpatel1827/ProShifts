// What the manager is told after inviting someone. When the server could not email the login
// details (email is off in development, or sending failed) it returns the temporary password,
// and the manager has to pass it on — otherwise the new employee could never sign in.
export type InviteResult = { emailSent?: boolean | null; tempPassword?: string | null } | null | undefined;

export function inviteOutcome(email: string, result: InviteResult): { title: string; body: string } {
    if (result?.emailSent) {
        return { title: 'Invite sent ✓', body: `An email with login details has been sent to ${email}.` };
    }
    if (result?.tempPassword) {
        return {
            title: 'Employee added — email not sent',
            body:
                `${email} can sign in now, but the login email couldn't be sent.\n\n` +
                `Give them this temporary password privately:\n${result.tempPassword}\n\n` +
                `They should change it after signing in.`,
        };
    }
    return {
        title: 'Employee added — email not sent',
        body: `${email} was added, but the login email couldn't be sent. Use "Resend login details" for them on the Team page of the web app.`,
    };
}
