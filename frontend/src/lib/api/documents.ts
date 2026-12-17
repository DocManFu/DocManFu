import { apiFetch, apiUpload, apiDownload } from './client.js';
import type {
	PaginatedResponse,
	SearchPaginatedResponse,
	DocumentDetail,
	DocumentUpdateRequest,
	UploadResponse,
	ReprocessResponse,
	ListDocumentsParams,
	SearchDocumentsParams,
	BulkTagRequest,
	BulkDeleteRequest,
	BulkReprocessRequest,
	SearchSuggestionsResponse,
	TranslateQueryResponse,
	AskArchiveResponse,
	RelatedDocumentItem,
} from '$lib/types/index.js';

function buildQuery(params: Record<string, string | number | undefined>): string {
	const entries = Object.entries(params).filter(([, v]) => v !== undefined && v !== '');
	if (entries.length === 0) return '';
	return '?' + new URLSearchParams(entries.map(([k, v]) => [k, String(v)])).toString();
}

export function listDocuments(params: ListDocumentsParams = {}): Promise<PaginatedResponse> {
	return apiFetch<PaginatedResponse>(`/api/documents${buildQuery({ ...params })}`);
}

export function searchDocuments(params: SearchDocumentsParams): Promise<SearchPaginatedResponse> {
	return apiFetch<SearchPaginatedResponse>(`/api/documents/search${buildQuery({ ...params })}`);
}

export function getSearchSuggestions(): Promise<SearchSuggestionsResponse> {
	return apiFetch<SearchSuggestionsResponse>('/api/documents/search/suggestions');
}

export function translateSearchQuery(text: string): Promise<TranslateQueryResponse> {
	return apiFetch<TranslateQueryResponse>('/api/documents/search/translate', {
		method: 'POST',
		body: JSON.stringify({ text }),
	});
}

export function askArchive(question: string, filterQ?: string): Promise<AskArchiveResponse> {
	return apiFetch<AskArchiveResponse>('/api/documents/search/ask', {
		method: 'POST',
		body: JSON.stringify({ question, filter_q: filterQ || undefined }),
	});
}

export function getRelatedDocuments(id: string, limit = 5): Promise<RelatedDocumentItem[]> {
	return apiFetch<RelatedDocumentItem[]>(`/api/documents/${id}/related?limit=${limit}`);
}

export function getDocument(id: string): Promise<DocumentDetail> {
	return apiFetch<DocumentDetail>(`/api/documents/${id}`);
}

export function updateDocument(id: string, data: DocumentUpdateRequest): Promise<DocumentDetail> {
	return apiFetch<DocumentDetail>(`/api/documents/${id}`, {
		method: 'PUT',
		body: JSON.stringify(data),
	});
}

export function deleteDocument(id: string): Promise<{ detail: string }> {
	return apiFetch<{ detail: string }>(`/api/documents/${id}`, { method: 'DELETE' });
}

export function uploadDocument(file: File): Promise<UploadResponse> {
	return apiUpload<UploadResponse>('/api/documents/upload', file);
}

export function reprocessDocument(id: string, aiOnly = false): Promise<ReprocessResponse> {
	return apiFetch<ReprocessResponse>(`/api/documents/${id}/reprocess?ai_only=${aiOnly}`, {
		method: 'POST',
	});
}

/** Permanently remove pages (1-based) from a PDF document. */
export function deletePdfPages(id: string, pages: number[]): Promise<DocumentDetail> {
	return apiFetch<DocumentDetail>(`/api/documents/${id}/pages/delete`, {
		method: 'POST',
		body: JSON.stringify({ pages }),
	});
}

export function getDownloadUrl(id: string): string {
	return `/api/documents/${id}/download`;
}

// --- Bulk operations ---

export function bulkTagDocuments(data: BulkTagRequest): Promise<{ detail: string }> {
	return apiFetch<{ detail: string }>('/api/documents/bulk/tag', {
		method: 'POST',
		body: JSON.stringify(data),
	});
}

export function bulkDeleteDocuments(data: BulkDeleteRequest): Promise<{ detail: string }> {
	return apiFetch<{ detail: string }>('/api/documents/bulk/delete', {
		method: 'POST',
		body: JSON.stringify(data),
	});
}

export function bulkReprocessDocuments(
	data: BulkReprocessRequest,
): Promise<{ detail: string; jobs: Array<{ job_id: string; document_id: string }> }> {
	return apiFetch('/api/documents/bulk/reprocess', {
		method: 'POST',
		body: JSON.stringify(data),
	});
}

export function downloadDocument(id: string, filename: string): Promise<void> {
	return apiDownload(`/api/documents/${id}/download`, filename);
}

export function downloadExportCsv(params: Record<string, string | undefined> = {}): Promise<void> {
	return apiDownload(`/api/documents/export/csv${buildQuery(params)}`, 'documents.csv');
}
