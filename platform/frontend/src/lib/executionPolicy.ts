export type RemoteResultPolicy = 'manual' | 'automatic';
export interface ExecutionPolicy { remote_result_policy: RemoteResultPolicy }
export const RESULT_POLICY_DEFAULT_KEY = 'bms.remoteResultPolicy.default.v1';
let draft: ExecutionPolicy | undefined;
export const normalizeResultPolicy = (value: unknown): RemoteResultPolicy => value === 'automatic' ? 'automatic' : 'manual';
export function newJobExecutionPolicy(): ExecutionPolicy {
    if (typeof window === 'undefined') return { remote_result_policy: 'automatic' };
    const stored = window.localStorage.getItem(RESULT_POLICY_DEFAULT_KEY);
    if (stored === null) return { remote_result_policy: 'automatic' };
    return { remote_result_policy: normalizeResultPolicy(stored) };
}
export function setDraftExecutionPolicy(value: ExecutionPolicy | undefined) {
    const previous = submissionExecutionPolicy().remote_result_policy;
    draft = value;
    if (typeof window !== 'undefined' && previous !== submissionExecutionPolicy().remote_result_policy) {
        window.dispatchEvent(new Event('bms:execution-policy-change'));
    }
}
export function submissionExecutionPolicy(): ExecutionPolicy { return draft ?? newJobExecutionPolicy(); }
export function saveNewJobExecutionPolicy(value: ExecutionPolicy) {
    window.localStorage.setItem(RESULT_POLICY_DEFAULT_KEY, value.remote_result_policy);
}
export function initialExecutionPolicy(): ExecutionPolicy {
    // A clone is saved job authority, never the current new-job preference.
    const rawClone = typeof window === 'undefined' ? null : window.localStorage.getItem('clonedJobData');
    if (rawClone) {
        try {
            const source = JSON.parse(rawClone);
            if (source) return { remote_result_policy: normalizeResultPolicy(source.execution_policy?.remote_result_policy ?? source.params?.remote_result_policy) };
        } catch {
            // Malformed clone data cannot authorize automatic return.
            return { remote_result_policy: 'manual' };
        }
    }
    return newJobExecutionPolicy();
}
