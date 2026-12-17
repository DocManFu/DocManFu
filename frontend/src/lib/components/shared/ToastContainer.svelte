<script lang="ts">
	import { flip } from 'svelte/animate';
	import { toasts } from '$lib/stores/toast.js';
	import { pop, drop, listFlip } from '$lib/utils/motion.js';
	import Toast from './Toast.svelte';
</script>

<!-- Always rendered so the last toast can play its exit and the live region stays stable -->
<div
	class="fixed top-4 right-4 z-50 flex flex-col items-end gap-2 pointer-events-none"
	role="status"
	aria-live="polite"
>
	{#each $toasts as toast (toast.id)}
		<div
			class="pointer-events-auto"
			animate:flip={listFlip()}
			in:pop={{ x: 24, scale: 0.98 }}
			out:drop={{ x: 12, duration: 90 }}
		>
			<Toast {toast} />
		</div>
	{/each}
</div>
