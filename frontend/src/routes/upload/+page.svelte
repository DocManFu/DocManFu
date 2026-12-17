<script lang="ts">
	import { flip } from 'svelte/animate';
	import { pop, drop, listFlip } from '$lib/utils/motion.js';
	import DropZone from '$lib/components/upload/DropZone.svelte';
	import UploadProgress from '$lib/components/upload/UploadProgress.svelte';
	import { uploadDocument } from '$lib/api/documents.js';
	import { jobStore } from '$lib/stores/jobs.js';
	import { toasts } from '$lib/stores/toast.js';

	interface UploadItem {
		id: number;
		file: File;
		status: 'uploading' | 'pending' | 'processing' | 'completed' | 'failed';
		progress: number;
		error: string | null;
		jobId: string | null;
		/** Position within the batch it was added in, for the entrance stagger */
		batchIndex: number;
	}

	let uploads = $state<UploadItem[]>([]);
	let nextId = 0;
	let uploading = $state(false);

	async function handleFiles(files: File[]) {
		const startIndex = uploads.length;
		const newItems: UploadItem[] = files.map((file, batchIndex) => ({
			id: nextId++,
			file,
			status: 'uploading' as const,
			progress: 0,
			error: null,
			jobId: null,
			batchIndex,
		}));

		uploads = [...uploads, ...newItems];

		for (let i = 0; i < newItems.length; i++) {
			await uploadFile(startIndex + i);
		}
	}

	async function uploadFile(index: number) {
		uploading = true;
		const item = uploads[index];
		try {
			uploads[index].progress = 50;
			const res = await uploadDocument(item.file);

			uploads[index].status = 'completed';
			uploads[index].progress = 100;
			uploads[index].jobId = res.job_id;

			jobStore.track(res.job_id, res.id, item.file.name);
			toasts.success(`${item.file.name} uploaded`);
		} catch (e) {
			uploads[index].status = 'failed';
			uploads[index].error = e instanceof Error ? e.message : 'Upload failed';
			toasts.error(`Failed to upload ${item.file.name}`);
		} finally {
			uploading = false;
		}
	}

	function clearCompleted() {
		uploads = uploads.filter((u) => u.status !== 'completed' && u.status !== 'failed');
	}

	let hasCompleted = $derived(
		uploads.some((u) => u.status === 'completed' || u.status === 'failed'),
	);
</script>

<svelte:head>
	<title>Upload - DocManFu</title>
</svelte:head>

<div class="page-container">
	<h1 class="text-2xl font-bold text-gray-900 dark:text-gray-100 mb-6">Upload Documents</h1>

	<DropZone onfiles={handleFiles} disabled={uploading} />

	{#if uploads.length > 0}
		<div class="mt-6">
			<div class="flex items-center justify-between mb-3">
				<h2 class="text-sm font-medium text-gray-700 dark:text-gray-300">Uploads</h2>
				{#if hasCompleted}
					<button class="btn-ghost btn-sm text-xs" onclick={clearCompleted}>Clear finished</button>
				{/if}
			</div>
			<div class="space-y-3">
				{#each uploads as item (item.id)}
					<!-- New uploads rise in as a list (stagger capped at 200ms); |global so the first batch animates as the list appears -->
					<div
						animate:flip={listFlip()}
						in:pop|global={{ y: 10, scale: 0.98, delay: Math.min(item.batchIndex * 40, 200) }}
						out:drop={{ duration: 90 }}
					>
						<UploadProgress
							fileName={item.file.name}
							status={item.status}
							progress={item.progress}
							error={item.error}
						/>
					</div>
				{/each}
			</div>
		</div>
	{/if}
</div>
