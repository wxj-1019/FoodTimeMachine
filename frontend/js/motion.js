/* 食光机 · 首屏揭示与弹窗动效 */
(function (window) {
    'use strict';
    const reducedQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    const focusableSelector = 'button:not(:disabled), a[href], input:not(:disabled):not([type="hidden"]), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]';
    const dialogs = [];
    let observer;
    let previousOverflow;

    function show(element) {
        observer?.unobserve(element);
        element.classList.remove('motion-pending');
        element.classList.add('is-visible');
    }

    function reveal(root = document) {
        if (reducedQuery.matches || !('IntersectionObserver' in window)) return;
        observer ||= new IntersectionObserver(entries => {
            entries.forEach(entry => {
                if (entry.isIntersecting) show(entry.target);
            });
        }, { threshold: 0 });

        root.querySelectorAll('.motion-reveal:not(.is-visible)').forEach(element => {
            element.classList.add('motion-pending');
            observer.observe(element);
        });
    }

    document.addEventListener('focusin', event => {
        const section = event.target.closest('.motion-pending');
        if (section) show(section);
    });
    reducedQuery.addEventListener('change', event => {
        if (event.matches) {
            document.querySelectorAll('.motion-pending').forEach(show);
            document.querySelectorAll('.motion-results').forEach(element => {
                element.getAnimations?.().forEach(animation => animation.cancel());
            });
        }
    });

    function refreshResults(element) {
        if (!element || reducedQuery.matches || !element.animate) return;
        element.getAnimations().forEach(animation => animation.cancel());
        element.animate([{ opacity: 0.68 }, { opacity: 1 }], {
            duration: 160, easing: 'ease-out'
        });
    }

    function canFocus(element) {
        return !!(element?.isConnected && element.getClientRects().length &&
            !element.closest('[inert]') && getComputedStyle(element).visibility === 'visible');
    }

    function focusDialog(entry) {
        const preferred = typeof entry.focus === 'string' ? entry.dialog.querySelector(entry.focus) : entry.focus;
        const fallback = Array.from(entry.dialog.querySelectorAll(focusableSelector)).find(canFocus);
        const target = canFocus(preferred) ? preferred : fallback || entry.dialog;
        target.focus({ preventScroll: true });
        if (entry.selectText && target === preferred) target.select?.();
    }

    function setDialogState(overlay, open, options = {}) {
        if (!overlay) return;
        const index = dialogs.findIndex(entry => entry.overlay === overlay);
        if (!open) {
            if (index === -1) return;
            const wasTop = index === dialogs.length - 1;
            const [entry] = dialogs.splice(index, 1);
            overlay.classList.remove('active');
            overlay.inert = true;
            const underlying = dialogs.at(-1);
            if (wasTop && underlying) underlying.overlay.inert = false;
            if (!dialogs.length) document.body.style.overflow = previousOverflow;
            if (wasTop) {
                if (canFocus(entry.trigger)) entry.trigger.focus({ preventScroll: true });
                else if (underlying) focusDialog(underlying);
            }
            return;
        }

        if (index !== -1) return;
        const dialog = overlay.querySelector('[role="dialog"], .modal, .app-dialog-box');
        if (!dialog) return;
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
        dialog.tabIndex = -1;
        const title = dialog.querySelector('.modal-title, .app-dialog-title, h1, h2, h3');
        if (title) {
            if (!title.id) title.id = `${overlay.id || 'dialog'}-title`;
            dialog.setAttribute('aria-labelledby', title.id);
        }
        if (!dialogs.length) {
            previousOverflow = document.body.style.overflow;
            document.body.style.overflow = 'hidden';
        } else {
            dialogs.at(-1).overlay.inert = true;
        }
        const entry = { overlay, dialog, trigger: document.activeElement, ...options };
        dialogs.push(entry);
        overlay.classList.add('motion-overlay');
        // Resolve the closed pose before the first transition from display: none.
        overlay.getBoundingClientRect();
        overlay.inert = false;
        overlay.classList.add('active');
        if (!overlay.dataset.motionBackdrop) {
            overlay.dataset.motionBackdrop = 'true';
            overlay.addEventListener('click', event => {
                const current = dialogs.at(-1);
                if (event.target === overlay && current?.overlay === overlay) current.dismiss?.();
            });
        }
        requestAnimationFrame(() => {
            if (dialogs.at(-1) === entry) focusDialog(entry);
        });
    }

    document.addEventListener('keydown', event => {
        const entry = dialogs.at(-1);
        if (!entry || event.defaultPrevented) return;
        if (event.key === 'Escape' && entry.dismiss) {
            event.preventDefault();
            event.stopImmediatePropagation();
            entry.dismiss();
        }
        if (event.key !== 'Tab') return;
        const controls = Array.from(entry.dialog.querySelectorAll(focusableSelector)).filter(canFocus);
        const first = controls[0];
        const last = controls.at(-1);
        const focused = document.activeElement;
        if (!first || !controls.includes(focused) || (event.shiftKey ? focused === first : focused === last)) {
            event.preventDefault();
            (event.shiftKey ? last || entry.dialog : first || entry.dialog).focus();
        }
    }, true);

    const CONFETTI_URL = 'https://cdn.jsdelivr.net/npm/canvas-confetti@1.9.3/dist/confetti.browser.min.js';
    const CONFETTI_TIMEOUT_MS = 15000;
    let confettiPromise = null;

    function loadConfetti() {
        if (typeof window.confetti === 'function') {
            return Promise.resolve(window.confetti);
        }
        if (confettiPromise) return confettiPromise;

        confettiPromise = new Promise(resolve => {
            const script = document.createElement('script');
            script.src = CONFETTI_URL;
            script.async = true;
            script.setAttribute('data-vendor', 'confetti');

            let settled = false;
            const finish = fn => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                script.removeEventListener('load', onLoad);
                script.removeEventListener('error', onError);
                resolve(typeof fn === 'function' ? fn : null);
            };
            const onLoad = () => finish(window.confetti);
            const onError = () => finish(null);
            const timer = setTimeout(() => finish(null), CONFETTI_TIMEOUT_MS);

            script.addEventListener('load', onLoad);
            script.addEventListener('error', onError);
            (document.head || document.documentElement).appendChild(script);
        });
        return confettiPromise;
    }

    function celebrate(...args) {
        if (reducedQuery.matches || document.hidden) return Promise.resolve(null);
        return loadConfetti().then(fn => {
            if (typeof fn !== 'function' || reducedQuery.matches || document.hidden) return null;
            try {
                return fn(...args);
            } catch (_) {
                return null;
            }
        });
    }

    window.AppMotion = {
        reveal,
        refreshResults,
        setDialogState,
        celebrate,
        get reduced() { return reducedQuery.matches; }
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => reveal());
    else reveal();
})(window);
