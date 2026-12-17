/**
 * Shared motion for Svelte transitions. The easing curves are the same damped
 * springs as the CSS `--ease-spring` / `--ease-glide` tokens in app.css, so JS
 * and CSS motion feel like one system.
 *
 * Under `prefers-reduced-motion`, `pop` / `drop` / `swap` drop spatial movement
 * and keep a short opacity change, so state changes stay legible. For Svelte's
 * built-in `flip` and `slide`, pass `listFlip()` / `reducible()` so they turn
 * instant too.
 */
import { prefersReducedMotion } from 'svelte/motion';
import type { TransitionConfig } from 'svelte/transition';

/** Step response of a damped spring that starts with some velocity, normalized to 0..1. */
function springEasing(zeta: number, v0: number): (t: number) => number {
	const wd = Math.sqrt(1 - zeta * zeta);
	const b = (v0 - zeta) / wd;
	const x = (t: number) => 1 - Math.exp(-zeta * t) * (Math.cos(wd * t) - b * Math.sin(wd * t));
	// Settle time: the last moment the spring is more than 0.3% from rest.
	let settle = 0;
	for (let t = 0; t < 30; t += 0.01) if (Math.abs(x(t) - 1) > 0.003) settle = t;
	return (t) => (t >= 1 ? 1 : x(t * settle));
}

/** ~2.5% overshoot: arrivals and acknowledgements. */
export const spring = springEasing(0.88, 1.1);
/** Critically damped: progress and continuity, no overshoot. */
export const glide = springEasing(0.999, 1.3);

/** A duration that becomes 0 (instant) when the user prefers reduced motion. */
export const reducible = (ms: number) => (prefersReducedMotion.current ? 0 : ms);

/**
 * Params for `animate:flip` on lists. Siblings wait 60ms before closing a gap so a
 * removed item (90ms exit) has mostly faded before anything slides under it.
 */
export const listFlip = () => ({ delay: 60, duration: reducible(240), easing: glide });

const fadeIn = (t: number) => Math.min(1, t / 0.45);
const exitEase = (u: number) => u * u; // accelerate away

const reduced = (duration = 120, delay = 0): TransitionConfig => ({
	duration,
	delay,
	css: (t) => `opacity: ${t}`,
});

interface PopParams {
	delay?: number;
	duration?: number;
	scale?: number;
	x?: number;
	y?: number;
}

/** Arrive with a spring: scale and offset settle while opacity resolves early. */
export function pop(_node: Element, params: PopParams = {}): TransitionConfig {
	const { delay = 0, duration = 380, scale = 0.96, x = 0, y = 0 } = params;
	if (prefersReducedMotion.current) return reduced(150, delay);
	return {
		delay,
		duration,
		css: (t) => {
			const s = spring(t);
			const k = 1 - s;
			return `opacity: ${fadeIn(t)}; scale: ${1 - (1 - scale) * k}; translate: ${x * k}px ${y * k}px`;
		},
	};
}

/** Leave quickly: exits are faster than entrances and never overshoot. */
export function drop(_node: Element, params: PopParams = {}): TransitionConfig {
	const { delay = 0, duration = 140, scale = 0.97, x = 0, y = 0 } = params;
	if (prefersReducedMotion.current) return reduced(100, delay);
	return {
		delay,
		duration,
		css: (t, u) => {
			const k = exitEase(u);
			return `opacity: ${t}; scale: ${1 - (1 - scale) * k}; translate: ${x * k}px ${y * k}px`;
		},
	};
}

/** Icon swap: a small turn plus scale, for toggles such as the theme switch. */
export function swap(
	_node: Element,
	params: { delay?: number; duration?: number } = {},
): TransitionConfig {
	const { delay = 0, duration = 420 } = params;
	if (prefersReducedMotion.current) return reduced(150, delay);
	return {
		delay,
		duration,
		css: (t) => {
			const k = 1 - spring(t);
			return `opacity: ${fadeIn(t)}; scale: ${1 - 0.4 * k}; rotate: ${-60 * k}deg`;
		},
	};
}
