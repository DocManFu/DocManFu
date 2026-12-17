<script lang="ts">
	interface Props {
		progress: number;
	}

	let { progress }: Props = $props();

	let clamped = $derived(Math.max(0, Math.min(100, progress)));
	let done = $derived(clamped >= 100);
</script>

<!-- The fill is a full-width bar slid in with translate (compositor-only, keeps its rounded cap) -->
<div
	class="w-full bg-gray-200 dark:bg-gray-700 rounded-full h-1.5 overflow-hidden"
	role="progressbar"
	aria-valuemin="0"
	aria-valuemax="100"
	aria-valuenow={clamped}
>
	<div
		class="fill h-full w-full rounded-full {done ? 'bg-green-500' : 'bg-brand-500'}"
		style:translate="{clamped - 100}% 0"
	></div>
</div>

<style>
	.fill {
		transition:
			translate 700ms var(--ease-glide),
			background-color 240ms ease-out 200ms;

		@media (prefers-reduced-motion: reduce) {
			transition-duration: 150ms, 150ms;
			transition-delay: 0ms, 0ms;
		}
	}
</style>
