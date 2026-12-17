import { apiFetch } from './client.js';
import type {
	SavedSearch,
	SavedSearchCreateRequest,
	SavedSearchUpdateRequest,
} from '$lib/types/index.js';

export function listSavedSearches(): Promise<SavedSearch[]> {
	return apiFetch<SavedSearch[]>('/api/saved-searches');
}

export function createSavedSearch(data: SavedSearchCreateRequest): Promise<SavedSearch> {
	return apiFetch<SavedSearch>('/api/saved-searches', {
		method: 'POST',
		body: JSON.stringify(data),
	});
}

export function updateSavedSearch(
	id: string,
	data: SavedSearchUpdateRequest,
): Promise<SavedSearch> {
	return apiFetch<SavedSearch>(`/api/saved-searches/${id}`, {
		method: 'PUT',
		body: JSON.stringify(data),
	});
}

export function deleteSavedSearch(id: string): Promise<{ detail: string }> {
	return apiFetch<{ detail: string }>(`/api/saved-searches/${id}`, { method: 'DELETE' });
}
