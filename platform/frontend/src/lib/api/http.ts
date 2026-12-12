import axios from 'axios';

const API_BASE = '';

export const api = axios.create({
    baseURL: API_BASE,
});

api.interceptors.request.use((config) => {
    if (config.headers.get('X-BMS-Skip-Launch-Context') === '1') {
        config.headers.delete('X-BMS-Skip-Launch-Context');
        return config;
    }
    const launchContextId = typeof window !== 'undefined'
        ? new URLSearchParams(window.location.search).get('launch_context_id')
        : null;
    if (launchContextId) {
        config.headers.set('X-BMS-Launch-Context-ID', launchContextId);
    }
    return config;
});

export const EXECUTION_TARGET_STORAGE_KEY = 'bms.jobLauncher.executionTargetId';

export interface FileUploadResponse {
    filename: string;
    path: string;
    size: number;
}

export const uploadFile = async (path: string, file: File) => {
    const formData = new FormData();
    formData.append('path', path);
    formData.append('file', file);
    return api.post<FileUploadResponse>('/api/files/upload', formData, {
        headers: {
            'Content-Type': 'multipart/form-data',
        },
    });
};

export interface ImmutableFileUploadResponse extends FileUploadResponse {
    sha256: string;
    existing: boolean;
}

export const uploadImmutableFile = async (path: string, file: File, sha256: string) => {
    const formData = new FormData();
    formData.append('path', path);
    formData.append('sha256', sha256);
    formData.append('file', file);
    return api.post<ImmutableFileUploadResponse>('/api/files/upload-immutable-structure', formData, {
        headers: {
            'Content-Type': 'multipart/form-data',
        },
    });
};

export const buildFileDownloadUrl = (relativePath: string) =>
    `/api/files/download/${encodeURIComponent(relativePath)}`;

export const buildFileStreamUrl = (relativePath: string) =>
    `/api/files/stream/${encodeURIComponent(relativePath)}`;

export class VisibleApiError extends Error {
    readonly status: number | null;
    readonly detail: string;

    constructor(message: string, status: number | null, detail: string) {
        super(message);
        this.name = 'VisibleApiError';
        this.status = status;
        this.detail = detail;
    }
}
