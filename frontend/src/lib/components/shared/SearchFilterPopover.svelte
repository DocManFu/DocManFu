<script lang="ts">
	import { formatDocumentType } from '$lib/utils/format.js';
	import { pop, drop } from '$lib/utils/motion.js';
	import { DOCUMENT_TYPES, formatTerm } from '$lib/utils/searchQuery.js';

	interface Props {
		open: boolean;
		tags?: string[];
		companies?: string[];
		onApply: (fragment: string) => void;
		onClose: () => void;
	}

	let { open, tags = [], companies = [], onApply, onClose }: Props = $props();

	let selectedTypes = $state<string[]>([]);
	let selectedTag = $state('');
	let company = $state('');
	let dateAfter = $state('');
	let dateBefore = $state('');
	let amountMin = $state('');
	let amountMax = $state('');
	let account = $state('');
	let billStatus = $state('');
	let hasFields = $state<string[]>([]);

	const BILL_STATUSES = [
		{ value: '', label: 'Any status' },
		{ value: 'unpaid', label: 'Unpaid bill' },
		{ value: 'overdue', label: 'Overdue bill' },
		{ value: 'paid', label: 'Paid bill' },
		{ value: 'dismissed', label: 'Dismissed bill' },
		{ value: 'untagged', label: 'Untagged' },
		{ value: 'untyped', label: 'Untyped' },
	];

	const HAS_OPTIONS = [
		{ value: 'notes', label: 'Notes' },
		{ value: 'tags', label: 'Tags' },
		{ value: 'amount', label: 'Amount' },
		{ value: 'due', label: 'Due date' },
		{ value: 'account', label: 'Account #' },
	];

	function toggleType(t: string) {
		if (selectedTypes.includes(t)) {
			selectedTypes = selectedTypes.filter((x) => x !== t);
		} else {
			selectedTypes = [...selectedTypes, t];
		}
	}

	function toggleHas(field: string) {
		if (hasFields.includes(field)) {
			hasFields = hasFields.filter((x) => x !== field);
		} else {
			hasFields = [...hasFields, field];
		}
	}

	function resetForm() {
		selectedTypes = [];
		selectedTag = '';
		company = '';
		dateAfter = '';
		dateBefore = '';
		amountMin = '';
		amountMax = '';
		account = '';
		billStatus = '';
		hasFields = [];
	}

	function handleSubmit(e: Event) {
		e.preventDefault();
		const parts: string[] = [];

		if (selectedTypes.length > 0) {
			parts.push(`type:${selectedTypes.join(',')}`);
		}
		if (selectedTag.trim()) {
			parts.push(formatTerm('tag', selectedTag.trim()));
		}
		if (company.trim()) {
			parts.push(formatTerm('company', company.trim()));
		}
		if (dateAfter) {
			parts.push(`after:${dateAfter}`);
		}
		if (dateBefore) {
			parts.push(`before:${dateBefore}`);
		}
		if (amountMin && amountMax) {
			parts.push(`amount:${amountMin}..${amountMax}`);
		} else if (amountMin) {
			parts.push(`amount:>=${amountMin}`);
		} else if (amountMax) {
			parts.push(`amount:<=${amountMax}`);
		}
		if (account.trim()) {
			parts.push(formatTerm('account', account.trim()));
		}
		if (billStatus) {
			parts.push(`is:${billStatus}`);
		}
		for (const f of hasFields) {
			parts.push(`has:${f}`);
		}

		if (parts.length > 0) {
			onApply(parts.join(' '));
			resetForm();
		}
		onClose();
	}
</script>

{#if open}
	<form
		onsubmit={handleSubmit}
		class="card p-4 shadow-lg border border-gray-200 dark:border-gray-700 space-y-4 text-sm origin-top"
		aria-label="Visual filter builder"
		in:pop={{ y: -6, scale: 0.98 }}
		out:drop={{ y: -4, duration: 120 }}
	>
		<div class="flex items-center justify-between">
			<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100 flex items-center gap-1.5">
				<span class="i-lucide-sliders-horizontal text-brand-600 dark:text-brand-400"></span>
				Filter Builder
			</h2>
			<button
				type="button"
				class="btn-icon !p-1"
				aria-label="Close filter builder"
				onclick={onClose}
			>
				<span class="i-lucide-x text-sm"></span>
			</button>
		</div>

		<!-- Document Types (multi-select OR) -->
		<div>
			<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1.5">
				Document Type (select multiple for OR)
			</span>
			<div class="flex flex-wrap gap-1.5">
				{#each DOCUMENT_TYPES as dt (dt)}
					{@const active = selectedTypes.includes(dt)}
					<button
						type="button"
						class="px-2.5 py-1 rounded-full text-xs font-medium cursor-pointer transition-colors {active
							? 'bg-brand-600 text-white'
							: 'bg-gray-100 text-gray-700 hover:bg-gray-200 dark:bg-gray-700 dark:text-gray-200 dark:hover:bg-gray-600'}"
						onclick={() => toggleType(dt)}
					>
						{formatDocumentType(dt)}
					</button>
				{/each}
			</div>
		</div>

		<div class="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
			<!-- Company -->
			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1">Company</span>
				<input
					type="text"
					list="filter-companies"
					class="input-base text-sm"
					placeholder="e.g. Xfinity"
					bind:value={company}
				/>
				<datalist id="filter-companies">
					{#each companies as c (c)}
						<option value={c}></option>
					{/each}
				</datalist>
			</label>

			<!-- Tag -->
			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1">Tag</span>
				<input
					type="text"
					list="filter-tags"
					class="input-base text-sm"
					placeholder="e.g. utilities"
					bind:value={selectedTag}
				/>
				<datalist id="filter-tags">
					{#each tags as t (t)}
						<option value={t}></option>
					{/each}
				</datalist>
			</label>

			<!-- Status -->
			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1">Status</span>
				<select class="input-base text-sm" bind:value={billStatus}>
					{#each BILL_STATUSES as opt (opt.value)}
						<option value={opt.value}>{opt.label}</option>
					{/each}
				</select>
			</label>

			<!-- Date range -->
			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
					>Date after</span
				>
				<input type="date" class="input-base text-sm" bind:value={dateAfter} />
			</label>

			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
					>Date before</span
				>
				<input type="date" class="input-base text-sm" bind:value={dateBefore} />
			</label>

			<!-- Account # -->
			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
					>Account #</span
				>
				<input
					type="text"
					class="input-base text-sm"
					placeholder="e.g. 4821"
					bind:value={account}
				/>
			</label>

			<!-- Amount range -->
			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
					>Min amount ($)</span
				>
				<input
					type="number"
					step="0.01"
					min="0"
					class="input-base text-sm"
					placeholder="0.00"
					bind:value={amountMin}
				/>
			</label>

			<label class="block">
				<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1"
					>Max amount ($)</span
				>
				<input
					type="number"
					step="0.01"
					min="0"
					class="input-base text-sm"
					placeholder="500.00"
					bind:value={amountMax}
				/>
			</label>
		</div>

		<!-- Has fields -->
		<div>
			<span class="block text-xs font-medium text-gray-500 dark:text-gray-400 mb-1.5"
				>Must have</span
			>
			<div class="flex flex-wrap gap-2">
				{#each HAS_OPTIONS as opt (opt.value)}
					<label class="inline-flex items-center gap-1.5 text-xs cursor-pointer">
						<input
							type="checkbox"
							checked={hasFields.includes(opt.value)}
							onchange={() => toggleHas(opt.value)}
						/>
						<span>{opt.label}</span>
					</label>
				{/each}
			</div>
		</div>

		<div
			class="flex items-center justify-end gap-2 pt-2 border-t border-gray-100 dark:border-gray-700"
		>
			<button type="button" class="btn-ghost btn-sm" onclick={resetForm}>Clear</button>
			<button type="submit" class="btn-primary btn-sm">Add to search</button>
		</div>
	</form>
{/if}
