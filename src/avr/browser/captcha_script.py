"""Execution-scoped Turnstile capture installed before page JavaScript."""

# Configuration and the private property name are JSON encoded by the bridge.
# No console messages, network calls, provider keys or automatic solving occur.
CAPTURE_SCRIPT = r"""(config => {
    if (window !== window.top || location.href !== config.source) return;
    const documentId = crypto.randomUUID();
    let record = null, ambiguous = false, sequence = 0;
    const bounded = (value, limit) => typeof value === 'string'
        && value.length > 0 && value.length <= limit ? value : null;
    const pageChallenge = () => /^(just a moment[.…]+)$/i.test(document.title)
        || !!document.querySelector('#challenge-running, #challenge-stage');
    const resolve = value => {
        if (typeof value !== 'string') return value;
        try { return document.querySelector(value); } catch { return null; }
    };
    const matches = id => record && (id === undefined || id === record.id);
    const wrappers = new WeakMap();
    const wrap = api => {
        if (!api || typeof api !== 'object') return api;
        if (wrappers.has(api)) return wrappers.get(api);
        const proxy = new Proxy(api, {get(target, property) {
            const original = Reflect.get(target, property);
            if (typeof original !== 'function') return original;
            if (property === 'render') return (container, options = {}) => {
                const isPage = pageChallenge();
                const element = resolve(container);
                const form = element instanceof Element
                    ? element.closest(config.form) : null;
                if ((!isPage && (!form || config.inspection))
                    || typeof options.callback !== 'function') {
                    return original.call(target, container, options);
                }
                if (record) ambiguous = true;
                const id = 'avr-' + (++sequence);
                const fields = [];
                if (form) {
                    for (const name of config.fields) {
                        let input = form.querySelector(`[name="${name}"]`);
                        if (!input) {
                            input = document.createElement('input');
                            input.type = 'hidden'; input.name = name;
                            form.append(input);
                        }
                        fields.push(input);
                    }
                }
                record = {id, callback: options.callback, fields, token: '',
                    used: false, page: isPage, params: {
                        document: documentId, id, url: location.href,
                        sitekey: bounded(options.sitekey, 256),
                        action: options.action === undefined ? null
                            : bounded(options.action, 256),
                        data: options.cData === undefined ? null
                            : bounded(options.cData, 4096),
                        pagedata: options.chlPageData === undefined ? null
                            : bounded(options.chlPageData, 32768),
                        user_agent: bounded(navigator.userAgent, 1024),
                        page: isPage,
                    }};
                return id;
            };
            if (property === 'getResponse') return id => matches(id)
                ? record.token : original.call(target, id);
            if (property === 'isExpired') return id => matches(id)
                ? !record.token : original.call(target, id);
            if (property === 'execute') return (...args) => matches(args[0])
                ? undefined : original.apply(target, args);
            if (property === 'reset' || property === 'remove') return id => {
                if (!matches(id)) return original.call(target, id);
                record.fields.forEach(input => { input.value = ''; });
                record = null;
            };
            return original.bind(target);
        }});
        wrappers.set(api, proxy);
        wrappers.set(proxy, proxy);
        return proxy;
    };
    // Do not reserve window.turnstile: the loader checks property presence,
    // even when its value is undefined, to detect duplicate installations.
    const attach = () => {
        const api = window.turnstile;
        if (!api || typeof api !== 'object') return;
        try { Reflect.set(window, 'turnstile', wrap(api)); }
        catch { /* A read-only API remains unsupported. */ }
    };
    // Resource load events reach document but exclude window from their path.
    // Document capture runs before the script element's onload handler, for
    // both parser-inserted and dynamically appended API scripts.
    document.addEventListener('load', event => {
        if (event.target instanceof HTMLScriptElement) attach();
    }, true);
    window.addEventListener('DOMContentLoaded', attach, true);
    attach();
    Object.defineProperty(window, config.key, {value: {
        read: () => {
            attach();
            return ambiguous ? {ambiguous: true}
                : record ? {...record.params, used: record.used,
                    user_agent: bounded(navigator.userAgent, 1024)} : null;
        },
        apply: (document, id, token, userAgent) => {
            if (ambiguous || !record || record.used || document !== documentId
                || id !== record.id || location.href !== config.source
                || navigator.userAgent !== userAgent) {
                return 'stale';
            }
            record.used = true;
            record.token = token;
            record.fields.forEach(input => {
                input.value = token;
                input.dispatchEvent(new Event('input', {bubbles: true}));
                input.dispatchEvent(new Event('change', {bubbles: true}));
            });
            try { record.callback(token); } catch { return 'callback_failed'; }
            return 'applied';
        }
    }});
})"""
