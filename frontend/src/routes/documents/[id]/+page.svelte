<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { attemptTokenRefresh, getAuthHeader } from '$lib/api/client.js';
	import {
		getDocument,
		getRelatedDocuments,
		updateDocument,
		deleteDocument,
		reprocessDocument,
		getDownloadUrl,
		downloadDocument,
		deletePdfPages,
	} from '$lib/api/documents.js';
	import { updateBillStatus, updateBillDueDate } from '$lib/api/bills.js';
	import { getDocumentJobHistory } from '$lib/api/jobs.js';
	import type {
		DocumentDetail,
		DocumentUpdateRequest,
		JobStatusResponse,
		RelatedDocumentItem,
	} from '$lib/types/index.js';
	import DocumentMeta from '$lib/components/documents/DocumentMeta.svelte';
	import PdfPreview from '$lib/components/documents/PdfPreview.svelte';
	import TagInput from '$lib/components/tags/TagInput.svelte';
	import ConfirmDialog from '$lib/components/shared/ConfirmDialog.svelte';
	import LoadingSpinner from '$lib/components/shared/LoadingSpinner.svelte';
	import { toasts } from '$lib/stores/toast.js';
	import { jobStore } from '$lib/stores/jobs.js';
	import { documentsListUrl } from '$lib/stores/preferences.js';
	import { formatFileSize, parseLocalDate } from '$lib/utils/format.js';

	let doc = $state<DocumentDetail | null>(null);
	let loading = $state(true);
	let error = $state('');

	// Edit state — original name
	let editingName = $state(false);
	let editName = $state('');
	let saving = $state(false);

	// Edit state — AI-generated name
	let editingAiName = $state(false);
	let editAiName = $state('');
	let savingAiName = $state(false);

	// Delete state
	let showDeleteDialog = $state(false);
	let deleting = $state(false);

	// Reprocess state
	let reprocessing = $state<'all' | 'ai' | null>(null);

	// Bumped after pages are removed so the viewer reloads the rewritten PDF
	let pdfVersion = $state(0);

	// Bill state
	let updatingBill = $state(false);
	let editingDueDate = $state(false);
	let editDueDate = $state('');

	// Notes state
	let editingNotes = $state(false);
	let editNotes = $state('');
	let savingNotes = $state(false);

	// Copy state
	let copied = $state(false);

	// Processing log
	let showProcessingLog = $state(false);
	let jobHistory = $state<JobStatusResponse[]>([]);
	let loadingJobs = $state(false);

	// Related documents
	let relatedDocs = $state<RelatedDocumentItem[]>([]);
	let loadingRelated = $state(false);

	let searchQuery = $derived($page.url.searchParams.get('q') ?? '');
	let initialPage = $derived.by(() => {
		const raw = $page.url.searchParams.get('page');
		const n = raw ? parseInt(raw, 10) : NaN;
		return Number.isFinite(n) && n > 0 ? n : null;
	});
	let backUrl = $derived($documentsListUrl || '/documents');
	let backLabel = $derived(backUrl.startsWith('/search') ? 'Back to search' : 'Back to documents');
	let imageBlobUrl = $state<string | null>(null);

	$effect(() => {
		const currentDoc = doc;
		if (!currentDoc || !currentDoc.mime_type.startsWith('image/')) {
			imageBlobUrl = null;
			return;
		}

		const controller = new AbortController();
		let objectUrl: string | null = null;
		const url = getDownloadUrl(currentDoc.id);

		(async () => {
			try {
				let res = await fetch(url, {
					headers: getAuthHeader(),
					signal: controller.signal,
				});
				if (res.status === 401) {
					const refreshed = await attemptTokenRefresh();
					if (refreshed) {
						res = await fetch(url, {
							headers: getAuthHeader(),
							signal: controller.signal,
						});
					}
				}
				if (!res.ok || controller.signal.aborted) return;
				const blob = await res.blob();
				if (controller.signal.aborted) return;
				objectUrl = URL.createObjectURL(blob);
				imageBlobUrl = objectUrl;
			} catch (err) {
				if (err instanceof DOMException && err.name === 'AbortError') return;
			}
		})();

		return () => {
			controller.abort();
			if (objectUrl) URL.revokeObjectURL(objectUrl);
			imageBlobUrl = null;
		};
	});

	let isBill = $derived(
		doc?.document_type === 'bill' || doc?.document_type === 'invoice' || !!doc?.bill_status,
	);

	let displayName = $derived(doc?.ai_generated_name || doc?.original_name || '');

	async function loadDocument(id = $page.params.id!) {
		loading = true;
		error = '';
		relatedDocs = [];
		try {
			doc = await getDocument(id);
			loadingRelated = true;
			getRelatedDocuments(id, 5)
				.then((items) => {
					if (doc?.id === id) relatedDocs = items;
				})
				.catch(() => {
					// Non-fatal
				})
				.finally(() => {
					loadingRelated = false;
				});
		} catch (e) {
			error = e instanceof Error ? e.message : 'Failed to load document';
		} finally {
			loading = false;
		}
	}

	function startEditName() {
		editName = doc?.original_name ?? '';
		editingName = true;
	}

	async function saveName() {
		if (!doc || !editName.trim()) return;
		saving = true;
		try {
			doc = await updateDocument(doc.id, { original_name: editName.trim() });
			editingName = false;
			toasts.success('Name updated');
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to update name');
		} finally {
			saving = false;
		}
	}

	function cancelEditName() {
		editingName = false;
	}

	function startEditAiName() {
		editAiName = doc?.ai_generated_name ?? '';
		editingAiName = true;
	}

	async function saveAiName() {
		if (!doc || !editAiName.trim()) return;
		savingAiName = true;
		try {
			doc = await updateDocument(doc.id, { ai_generated_name: editAiName.trim() });
			editingAiName = false;
			toasts.success('AI name updated');
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to update AI name');
		} finally {
			savingAiName = false;
		}
	}

	function cancelEditAiName() {
		editingAiName = false;
	}

	function startEditNotes() {
		editNotes = doc?.notes ?? '';
		editingNotes = true;
	}

	async function saveNotes() {
		if (!doc) return;
		savingNotes = true;
		try {
			doc = await updateDocument(doc.id, { notes: editNotes });
			editingNotes = false;
			toasts.success('Notes saved');
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to save notes');
		} finally {
			savingNotes = false;
		}
	}

	function cancelEditNotes() {
		editingNotes = false;
	}

	function handleAiNameKeydown(e: KeyboardEvent) {
		if (e.key === 'Enter') saveAiName();
		if (e.key === 'Escape') cancelEditAiName();
	}

	async function handleMetaUpdate(fields: DocumentUpdateRequest) {
		if (!doc) return;
		doc = await updateDocument(doc.id, fields);
		toasts.success('AI analysis updated');
	}

	async function handleTagsChange(tagNames: string[]) {
		if (!doc) return;
		try {
			doc = await updateDocument(doc.id, { tags: tagNames });
			toasts.success('Tags updated');
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to update tags');
		}
	}

	async function handleDelete() {
		if (!doc) return;
		deleting = true;
		try {
			await deleteDocument(doc.id);
			toasts.success('Document deleted');
			goto(backUrl);
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to delete document');
		} finally {
			deleting = false;
			showDeleteDialog = false;
		}
	}

	async function handleReprocess(aiOnly = false) {
		if (!doc) return;
		reprocessing = aiOnly ? 'ai' : 'all';
		try {
			const res = await reprocessDocument(doc.id, aiOnly);
			for (const job of res.jobs) {
				jobStore.track(job.job_id, doc.id, displayName);
			}
			toasts.success(res.message);
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to reprocess');
		} finally {
			reprocessing = null;
		}
	}

	async function handleDeletePages(pages: number[]) {
		if (!doc) return;
		const before = doc.file_size;
		try {
			doc = await deletePdfPages(doc.id, pages);
			pdfVersion++;
			const saved = before - doc.file_size;
			const n = pages.length;
			toasts.success(
				`Removed ${n} ${n === 1 ? 'page' : 'pages'}` +
					(saved > 0 ? `, saved ${formatFileSize(saved)}` : ''),
			);
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to remove pages');
			throw e;
		}
	}

	async function handleBillStatus(status: 'paid' | 'dismissed' | 'unpaid') {
		if (!doc) return;
		updatingBill = true;
		try {
			const res = await updateBillStatus(doc.id, status);
			doc.bill_status = res.bill_status;
			doc.bill_paid_at = res.bill_paid_at;
			window.dispatchEvent(new CustomEvent('docmanfu:bills-updated'));
			toasts.success(res.detail);
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to update bill status');
		} finally {
			updatingBill = false;
		}
	}

	function startEditDueDate() {
		editDueDate = doc?.bill_due_date?.slice(0, 10) ?? '';
		editingDueDate = true;
	}

	async function handleDueDateSave() {
		if (!doc) return;
		updatingBill = true;
		try {
			const res = await updateBillDueDate(doc.id, editDueDate || null);
			doc.bill_due_date = res.bill_due_date;
			editingDueDate = false;
			toasts.success('Due date updated');
		} catch (e) {
			toasts.error(e instanceof Error ? e.message : 'Failed to update due date');
		} finally {
			updatingBill = false;
		}
	}

	async function toggleProcessingLog() {
		showProcessingLog = !showProcessingLog;
		if (showProcessingLog && jobHistory.length === 0 && doc) {
			loadingJobs = true;
			try {
				jobHistory = await getDocumentJobHistory(doc.id);
			} catch {
				// silently fail
			} finally {
				loadingJobs = false;
			}
		}
	}

	function formatJobType(type: string): string {
		switch (type) {
			case 'ocr':
				return 'OCR';
			case 'ai_analysis':
				return 'AI Analysis';
			case 'file_organization':
				return 'File Organization';
			default:
				return type;
		}
	}

	function formatJobStatus(status: string): { label: string; classes: string } {
		switch (status) {
			case 'completed':
				return {
					label: 'Completed',
					classes: 'bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400',
				};
			case 'failed':
				return {
					label: 'Failed',
					classes: 'bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-400',
				};
			case 'processing':
				return {
					label: 'Processing',
					classes: 'bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-400',
				};
			case 'pending':
				return {
					label: 'Pending',
					classes: 'bg-gray-100 text-gray-600 dark:bg-gray-700 dark:text-gray-400',
				};
			default:
				return {
					label: status,
					classes: 'bg-gray-100 text-gray-600 dark:bg-gray-700 dark:text-gray-400',
				};
		}
	}

	function formatDateTime(iso: string): string {
		return new Date(iso).toLocaleString();
	}

	function handleNameKeydown(e: KeyboardEvent) {
		if (e.key === 'Enter') saveName();
		if (e.key === 'Escape') cancelEditName();
	}

	let loadedDocId = '';
	$effect(() => {
		const id = $page.params.id;
		if (id && id !== loadedDocId) {
			loadedDocId = id;
			loadDocument(id);
		}
	});

	onMount(() => {
		const unsubDocUpdated = jobStore.onDocumentUpdated((event) => {
			if (doc && event.document_id === doc.id) {
				loadDocument(doc.id);
			}
		});
		return () => unsubDocUpdated();
	});
</script>

<svelte:head>
	<title>{displayName || 'Document'} - DocManFu</title>
</svelte:head>

{#if loading}
	<div class="page-container">
		<LoadingSpinner />
	</div>
{:else if error}
	<div class="page-container">
		<div class="text-center py-16">
			<span class="i-lucide-alert-circle text-4xl text-red-400 mb-4 block mx-auto"></span>
			<p class="text-gray-600 dark:text-gray-400 mb-4">{error}</p>
			<a href={backUrl} class="btn-primary no-underline">Back to Documents</a>
		</div>
	</div>
{:else if doc}
	<div class="flex flex-col md:flex-row h-auto md:h-[calc(100vh-4rem)]">
		<!-- Metadata follows the reader on mobile and remains the left sidebar on desktop. -->
		<div
			class="order-2 md:order-1 w-full md:w-sm flex-shrink-0 border-t md:border-t-0 md:border-r border-gray-200 dark:border-gray-700 overflow-y-auto p-4 space-y-4 bg-white dark:bg-gray-900"
		>
			<a
				href={backUrl}
				class="inline-flex items-center gap-1 text-sm text-gray-500 hover:text-gray-700 dark:hover:text-gray-300 no-underline"
			>
				<span class="i-lucide-arrow-left"></span>
				{backLabel}
			</a>

			<!-- Name -->
			<div>
				{#if doc.ai_generated_name}
					<!-- AI name (primary display) -->
					{#if editingAiName}
						<div class="flex items-center gap-2">
							<input
								type="text"
								class="input-base text-base font-bold flex-1"
								bind:value={editAiName}
								onkeydown={handleAiNameKeydown}
							/>
							<button class="btn-primary btn-sm" onclick={saveAiName} disabled={savingAiName}
								>Save</button
							>
							<button class="btn-ghost btn-sm" onclick={cancelEditAiName}>Cancel</button>
						</div>
					{:else}
						<div class="flex items-center gap-1 group">
							<h1 class="text-lg font-bold text-gray-900 dark:text-gray-100 break-words">
								{doc.ai_generated_name}
							</h1>
							<button
								class="btn-icon opacity-0 group-hover:opacity-100 flex-shrink-0"
								title="Edit AI name"
								onclick={startEditAiName}
							>
								<span class="i-lucide-pencil text-sm"></span>
							</button>
						</div>
					{/if}
					<!-- Original name (secondary, also editable) -->
					{#if editingName}
						<div class="flex items-center gap-2 mt-1">
							<input
								type="text"
								class="input-base text-sm flex-1"
								bind:value={editName}
								onkeydown={handleNameKeydown}
							/>
							<button class="btn-primary btn-sm" onclick={saveName} disabled={saving}>Save</button>
							<button class="btn-ghost btn-sm" onclick={cancelEditName}>Cancel</button>
						</div>
					{:else}
						<div class="flex items-center gap-1 group mt-1">
							<p class="text-sm text-gray-500 dark:text-gray-400">Original: {doc.original_name}</p>
							<button
								class="btn-icon opacity-0 group-hover:opacity-100 flex-shrink-0"
								title="Edit original name"
								onclick={startEditName}
							>
								<span class="i-lucide-pencil text-xs"></span>
							</button>
						</div>
					{/if}
				{:else}
					<!-- No AI name — original name is primary -->
					{#if editingName}
						<div class="flex items-center gap-2">
							<input
								type="text"
								class="input-base text-base font-bold flex-1"
								bind:value={editName}
								onkeydown={handleNameKeydown}
							/>
							<button class="btn-primary btn-sm" onclick={saveName} disabled={saving}>Save</button>
							<button class="btn-ghost btn-sm" onclick={cancelEditName}>Cancel</button>
						</div>
					{:else}
						<div class="flex items-center gap-1 group">
							<h1 class="text-lg font-bold text-gray-900 dark:text-gray-100 break-words">
								{doc.original_name}
							</h1>
							<button
								class="btn-icon opacity-0 group-hover:opacity-100 flex-shrink-0"
								title="Edit name"
								onclick={startEditName}
							>
								<span class="i-lucide-pencil text-sm"></span>
							</button>
						</div>
					{/if}
				{/if}
			</div>

			<!-- Actions -->
			<div class="flex flex-wrap items-center gap-2">
				<button
					class="btn-secondary btn-sm"
					onclick={() => doc && downloadDocument(doc.id, displayName + '.pdf')}
				>
					<span class="i-lucide-download mr-1"></span>Download
				</button>
				<button
					type="button"
					class="btn-secondary btn-sm"
					onclick={() => handleReprocess()}
					disabled={reprocessing !== null}
					title="Run OCR again, then AI analysis"
				>
					<span class="i-lucide-refresh-cw mr-1 {reprocessing === 'all' ? 'animate-spin' : ''}"
					></span>
					Reprocess
				</button>
				{#if doc.processed_date || doc.content_text}
					<button
						type="button"
						class="btn-secondary btn-sm"
						onclick={() => handleReprocess(true)}
						disabled={reprocessing !== null}
						title="Keep the OCR text and run only AI analysis again"
					>
						<span class="i-lucide-sparkles mr-1 {reprocessing === 'ai' ? 'animate-pulse' : ''}"
						></span>
						Reprocess AI
					</button>
				{/if}
				<button class="btn-danger btn-sm" onclick={() => (showDeleteDialog = true)}>
					<span class="i-lucide-trash-2 mr-1"></span>Delete
				</button>
			</div>

			<!-- Bill Status -->
			{#if isBill}
				<div class="card p-4">
					<h3
						class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-3 flex items-center gap-1"
					>
						<span class="i-lucide-receipt"></span>
						Bill Info
					</h3>
					<div class="space-y-2 text-sm">
						<div class="flex items-center justify-between">
							<span class="text-gray-500 dark:text-gray-400">Status</span>
							{#if doc.bill_status === 'unpaid'}
								<span
									class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-400"
									>Unpaid</span
								>
							{:else if doc.bill_status === 'paid'}
								<span
									class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400"
									>Paid</span
								>
							{:else if doc.bill_status === 'dismissed'}
								<span
									class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-gray-100 text-gray-600 dark:bg-gray-700 dark:text-gray-400"
									>Dismissed</span
								>
							{:else}
								<span class="text-gray-400">—</span>
							{/if}
						</div>
						<div class="flex items-center justify-between">
							<span class="text-gray-500 dark:text-gray-400">Due Date</span>
							{#if editingDueDate}
								<div class="flex items-center gap-1">
									<input
										type="date"
										class="input-base text-sm w-36"
										bind:value={editDueDate}
										onkeydown={(e) => {
											if (e.key === 'Enter') handleDueDateSave();
											if (e.key === 'Escape') editingDueDate = false;
										}}
									/>
									<button
										class="btn-primary btn-sm"
										onclick={handleDueDateSave}
										disabled={updatingBill}>Save</button
									>
									<button class="btn-ghost btn-sm" onclick={() => (editingDueDate = false)}
										>Cancel</button
									>
								</div>
							{:else if doc.bill_due_date}
								<span class="inline-flex items-center gap-1 group">
									<span class="text-gray-900 dark:text-gray-100"
										>{parseLocalDate(doc.bill_due_date).toLocaleDateString()}</span
									>
									<button
										class="btn-icon opacity-0 group-hover:opacity-100"
										title="Edit due date"
										onclick={startEditDueDate}
									>
										<span class="i-lucide-pencil text-xs"></span>
									</button>
								</span>
							{:else}
								<button
									class="text-blue-500 hover:text-blue-700 dark:text-blue-400 dark:hover:text-blue-300 text-sm"
									onclick={startEditDueDate}
								>
									Add due date
								</button>
							{/if}
						</div>
						{#if doc.ai_metadata?.payment_url && typeof doc.ai_metadata.payment_url === 'string'}
							{@const rawUrl = doc.ai_metadata.payment_url as string}
							{@const payUrl = /^https?:\/\//i.test(rawUrl) ? rawUrl : `https://${rawUrl}`}
							<div class="flex items-center justify-between">
								<span class="text-gray-500 dark:text-gray-400">Pay Online</span>
								<a
									href={payUrl}
									target="_blank"
									rel="noopener noreferrer"
									class="text-blue-500 hover:text-blue-700 dark:text-blue-400 dark:hover:text-blue-300 text-sm inline-flex items-center gap-1"
								>
									{(() => {
										try {
											return new URL(payUrl).hostname;
										} catch {
											return rawUrl;
										}
									})()}
									<span class="i-lucide-external-link text-xs"></span>
								</a>
							</div>
						{/if}
						{#if doc.bill_paid_at}
							<div class="flex items-center justify-between">
								<span class="text-gray-500 dark:text-gray-400">Paid</span>
								<span class="text-gray-900 dark:text-gray-100"
									>{new Date(doc.bill_paid_at).toLocaleDateString()}</span
								>
							</div>
						{/if}
					</div>
					<div class="flex flex-wrap gap-2 mt-3">
						{#if doc.bill_status === 'unpaid'}
							<button
								class="btn-primary btn-sm"
								onclick={() => handleBillStatus('paid')}
								disabled={updatingBill}
							>
								<span class="i-lucide-check mr-1"></span>Mark Paid
							</button>
							<button
								class="btn-ghost btn-sm"
								onclick={() => handleBillStatus('dismissed')}
								disabled={updatingBill}
							>
								Not a Bill
							</button>
						{:else if doc.bill_status === 'paid' || doc.bill_status === 'dismissed'}
							<button
								class="btn-secondary btn-sm"
								onclick={() => handleBillStatus('unpaid')}
								disabled={updatingBill}
							>
								Mark Unpaid
							</button>
						{/if}
					</div>
				</div>
			{/if}

			<!-- Metadata -->
			<div class="card p-4">
				<DocumentMeta document={doc} onupdate={handleMetaUpdate} />
			</div>

			<!-- Tags -->
			<div class="card p-4">
				<h3
					class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-3 flex items-center gap-1"
				>
					<span class="i-lucide-tags"></span>
					Tags
				</h3>
				<TagInput tags={doc.tags} onchange={handleTagsChange} />
			</div>

			<!-- Notes -->
			<div class="card p-4">
				<div class="flex items-center justify-between mb-3">
					<h3 class="text-sm font-medium text-gray-700 dark:text-gray-300 flex items-center gap-1">
						<span class="i-lucide-notebook-pen"></span>
						Notes
					</h3>
					{#if !editingNotes}
						<button class="btn-ghost btn-sm" onclick={startEditNotes}>
							<span class="i-lucide-pencil text-xs mr-1"></span>
							{doc.notes ? 'Edit' : 'Add'}
						</button>
					{/if}
				</div>
				{#if editingNotes}
					<textarea
						class="input-base w-full text-sm resize-y min-h-24"
						bind:value={editNotes}
						placeholder="Add notes about this document..."
						onkeydown={(e) => {
							if (e.key === 'Escape') cancelEditNotes();
						}}
					></textarea>
					<div class="flex gap-2 mt-2">
						<button class="btn-primary btn-sm" onclick={saveNotes} disabled={savingNotes}>
							Save
						</button>
						<button class="btn-ghost btn-sm" onclick={cancelEditNotes}>Cancel</button>
					</div>
				{:else if doc.notes}
					<p class="text-sm text-gray-700 dark:text-gray-300 whitespace-pre-wrap">{doc.notes}</p>
				{:else}
					<p class="text-sm text-gray-400 dark:text-gray-500 italic">No notes yet.</p>
				{/if}
			</div>

			<!-- Content text -->
			{#if doc.content_text}
				<div class="card p-4">
					<div class="flex items-center justify-between mb-3">
						<h3
							class="text-sm font-medium text-gray-700 dark:text-gray-300 flex items-center gap-1"
						>
							<span class="i-lucide-text"></span>
							Extracted Text
						</h3>
						<button
							class="btn-ghost btn-sm flex items-center gap-1"
							title="Copy text to clipboard"
							onclick={() => {
								navigator.clipboard.writeText(doc?.content_text ?? '');
								copied = true;
								setTimeout(() => (copied = false), 2000);
							}}
						>
							<span class={copied ? 'i-lucide-check text-green-500' : 'i-lucide-copy'}></span>
							<span class="text-xs">{copied ? 'Copied!' : 'Copy'}</span>
						</button>
					</div>
					<pre
						class="text-sm text-gray-600 dark:text-gray-400 whitespace-pre-wrap bg-gray-50 dark:bg-gray-900 rounded-lg p-3 max-h-64 overflow-y-auto">{doc.content_text}</pre>
				</div>
			{/if}

			<!-- Related Documents -->
			{#if relatedDocs.length > 0 || loadingRelated}
				<div class="card p-4">
					<h2
						class="flex items-center gap-2 text-sm font-medium text-gray-700 dark:text-gray-300 mb-2.5"
					>
						<span class="i-lucide-sparkles text-brand-600 dark:text-brand-400"></span>
						Related Documents
					</h2>
					{#if loadingRelated && relatedDocs.length === 0}
						<div class="py-2 text-xs text-gray-400 flex items-center gap-1.5">
							<span class="i-lucide-loader-2 animate-spin"></span>
							Finding similar documents…
						</div>
					{:else}
						<ul class="space-y-2">
							{#each relatedDocs as rel (rel.id)}
								<li>
									<a
										href="/documents/{rel.id}"
										class="block p-2 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800 border border-gray-100 dark:border-gray-700/70 no-underline text-inherit transition-colors"
									>
										<div class="text-xs font-medium text-gray-900 dark:text-gray-100 truncate">
											{rel.ai_generated_name || rel.original_name}
										</div>
										<div
											class="flex flex-wrap items-center gap-1.5 mt-0.5 text-[11px] text-gray-500 dark:text-gray-400"
										>
											{#if rel.document_date}
												<span>{rel.document_date}</span>
											{/if}
											{#if rel.company}
												<span>· {rel.company}</span>
											{/if}
										</div>
										<div class="text-[11px] text-brand-600 dark:text-brand-400 mt-0.5">
											{rel.reason}
										</div>
									</a>
								</li>
							{/each}
						</ul>
					{/if}
				</div>
			{/if}

			<!-- Processing Log -->
			<div class="card p-4">
				<button
					class="flex items-center gap-2 w-full text-sm font-medium text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-gray-100"
					onclick={toggleProcessingLog}
				>
					<span
						class="{showProcessingLog ? 'i-lucide-chevron-down' : 'i-lucide-chevron-right'} text-xs"
					></span>
					<span class="i-lucide-activity"></span>
					Processing Log
				</button>

				{#if showProcessingLog}
					<div class="mt-3 space-y-3">
						{#if loadingJobs}
							<div class="flex items-center justify-center py-4">
								<div class="i-lucide-loader-2 animate-spin text-gray-400"></div>
							</div>
						{:else if jobHistory.length === 0}
							<p class="text-sm text-gray-500 dark:text-gray-400">No processing history found.</p>
						{:else}
							{#each jobHistory as job}
								<div class="border border-gray-100 dark:border-gray-700 rounded-lg p-3 text-sm">
									<div class="flex items-center justify-between mb-2">
										<span class="font-medium text-gray-900 dark:text-gray-100">
											{formatJobType(job.job_type)}
										</span>
										<span
											class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium {formatJobStatus(
												job.status,
											).classes}"
										>
											{formatJobStatus(job.status).label}
										</span>
									</div>
									<div class="text-xs text-gray-500 dark:text-gray-400 space-y-0.5">
										<div>Created: {formatDateTime(job.created_at)}</div>
										{#if job.completed_at}
											<div>Completed: {formatDateTime(job.completed_at)}</div>
										{/if}
									</div>
									{#if job.error_message}
										<div
											class="mt-2 text-xs text-red-600 dark:text-red-400 bg-red-50 dark:bg-red-900/20 rounded p-2"
										>
											{job.error_message}
										</div>
									{/if}
									{#if job.result_data && job.job_type === 'ai_analysis'}
										<div class="mt-2 space-y-1 text-xs">
											{#if job.result_data.document_type}
												<div class="flex justify-between">
													<span class="text-gray-500 dark:text-gray-400">Type</span>
													<span class="text-gray-900 dark:text-gray-100 font-medium"
														>{job.result_data.document_type}</span
													>
												</div>
											{/if}
											{#if job.result_data.suggested_name}
												<div class="flex justify-between gap-2">
													<span class="text-gray-500 dark:text-gray-400 flex-shrink-0">Name</span>
													<span class="text-gray-900 dark:text-gray-100 font-medium text-right"
														>{job.result_data.suggested_name}</span
													>
												</div>
											{/if}
											{#if job.result_data.confidence_score != null}
												<div class="flex justify-between">
													<span class="text-gray-500 dark:text-gray-400">Confidence</span>
													<span class="text-gray-900 dark:text-gray-100 font-medium"
														>{(Number(job.result_data.confidence_score) * 100).toFixed(0)}%</span
													>
												</div>
											{/if}
											{#if job.result_data.suggested_tags}
												<div class="flex justify-between gap-2">
													<span class="text-gray-500 dark:text-gray-400 flex-shrink-0">Tags</span>
													<span class="text-gray-900 dark:text-gray-100"
														>{(job.result_data.suggested_tags as string[]).join(', ')}</span
													>
												</div>
											{/if}
											{#if job.result_data.vision_used}
												<div class="flex justify-between">
													<span class="text-gray-500 dark:text-gray-400">Method</span>
													<span class="text-gray-900 dark:text-gray-100">Vision</span>
												</div>
											{/if}
										</div>
									{/if}
									{#if job.result_data && job.job_type === 'ocr'}
										<div class="mt-2 space-y-1 text-xs">
											{#if job.result_data.pages_processed}
												<div class="flex justify-between">
													<span class="text-gray-500 dark:text-gray-400">Pages</span>
													<span class="text-gray-900 dark:text-gray-100 font-medium"
														>{job.result_data.pages_processed}</span
													>
												</div>
											{/if}
											{#if job.result_data.text_length}
												<div class="flex justify-between">
													<span class="text-gray-500 dark:text-gray-400">Text Length</span>
													<span class="text-gray-900 dark:text-gray-100 font-medium"
														>{Number(job.result_data.text_length).toLocaleString()} chars</span
													>
												</div>
											{/if}
										</div>
									{/if}
								</div>
							{/each}
						{/if}
					</div>
				{/if}
			</div>
		</div>

		<!-- Reader is first and takes a usable viewport height on phones. -->
		<div class="document-viewer order-1 md:order-2 flex-1 min-w-0 h-[70dvh] md:h-auto">
			{#if doc.mime_type.startsWith('image/')}
				<div
					class="h-full flex items-center justify-center bg-gray-50 dark:bg-gray-800 p-4 overflow-auto"
				>
					{#if imageBlobUrl}
						<img
							src={imageBlobUrl}
							alt={displayName}
							class="max-w-full max-h-full object-contain rounded-lg shadow-lg"
						/>
					{/if}
				</div>
			{:else}
				{#key `${doc.id}:${pdfVersion}`}
					<PdfPreview
						src={pdfVersion ? `${getDownloadUrl(doc.id)}?v=${pdfVersion}` : getDownloadUrl(doc.id)}
						highlight={searchQuery}
						initialPage={pdfVersion ? null : initialPage}
						ondownload={() => doc && downloadDocument(doc.id, displayName + '.pdf')}
						ondeletepages={handleDeletePages}
					/>
				{/key}
			{/if}
		</div>
	</div>

	<ConfirmDialog
		open={showDeleteDialog}
		title="Delete Document"
		message="This will soft-delete the document. It won't appear in search results anymore. Are you sure?"
		confirmLabel={deleting ? 'Deleting...' : 'Delete'}
		onconfirm={handleDelete}
		oncancel={() => (showDeleteDialog = false)}
	/>
{/if}
