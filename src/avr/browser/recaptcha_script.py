"""Bind a checkbox reCAPTCHA v2 token to its existing native form field."""

# Serveur-minecraft.com uses auto-rendered standard v2 and a native form POST.
# No internal client traversal, callback fabrication or automatic submission.
RECAPTCHA_SCRIPT = r"""(config => {
    if (window !== window.top || location.href !== config.source) return;
    const documentId = crypto.randomUUID();
    let record = null, sequence = 0, api = null, reset = null;
    const invalid = () => ({ambiguous: true});
    const attach = () => {
        const current = window.grecaptcha;
        if (!current || typeof current.reset !== 'function'
            || typeof current.getResponse !== 'function') return false;
        if (api === current && current.reset === reset) return true;
        record = null;
        const original = current.reset;
        const wrapper = function(...args) {
            record = null;
            return original.apply(this, args);
        };
        try {
            if (!Reflect.set(current, 'reset', wrapper)
                || current.reset !== wrapper) return false;
        } catch { return false; }
        api = current; reset = wrapper;
        return true;
    };
    const read = () => {
        if (location.href !== config.source) return invalid();
        if (!attach()) return null;
        if (api.enterprise) return invalid();
        const forms = document.querySelectorAll(config.form);
        const widgets = document.querySelectorAll('.g-recaptcha');
        if (forms.length !== 1 || widgets.length > 1) return invalid();
        if (!widgets.length) return null;
        const form = forms[0], widget = widgets[0];
        if (form.method.toLowerCase() !== 'post'
            || form.action !== config.submit || !form.contains(widget)) {
            return invalid();
        }
        const sitekey = widget.getAttribute('data-sitekey');
        const size = widget.getAttribute('data-size') || 'normal';
        if (!sitekey || sitekey.length > 256
            || !['normal', 'compact'].includes(size)
            || ['data-callback', 'data-expired-callback',
                'data-error-callback', 'data-bind', 'data-s', 'data-action']
                .some(
                    name => (widget.getAttribute(name) || '').trim())) {
            return invalid();
        }
        const fields = form.querySelectorAll('[name="g-recaptcha-response"]');
        const anchors = widget.querySelectorAll(
            'iframe[src*="/recaptcha/api2/anchor"]');
        if (!fields.length || !anchors.length) return null;
        if (fields.length !== 1 || anchors.length !== 1
            || !(fields[0] instanceof HTMLTextAreaElement)
            || fields[0].disabled || fields[0].form !== form
            || !widget.contains(fields[0])) return invalid();
        const input = fields[0], anchor = anchors[0];
        let anchorUrl;
        try { anchorUrl = new URL(anchor.src); } catch { return invalid(); }
        if (anchorUrl.origin !== 'https://www.google.com'
            || anchorUrl.username || anchorUrl.password
            || anchorUrl.pathname !== '/recaptcha/api2/anchor'
            || anchorUrl.searchParams.get('k') !== sitekey) return invalid();
        // Only the reviewed declarative api.js contract is supported here.
        const scripts = Array.from(document.scripts).filter(script => {
            try {
                const url = new URL(script.src);
                return url.origin === 'https://www.google.com'
                    && url.pathname === '/recaptcha/api.js';
            } catch { return false; }
        });
        if (scripts.length !== 1) return invalid();
        const scriptUrl = new URL(scripts[0].src);
        if (scriptUrl.searchParams.has('onload')
            || (scriptUrl.searchParams.has('render')
                && scriptUrl.searchParams.get('render') !== 'onload')) {
            return invalid();
        }
        if (record && (record.form !== form || record.widget !== widget
            || record.input !== input || record.anchor !== anchor
            || record.anchorSrc !== anchor.src || record.sitekey !== sitekey
            || record.size !== size || record.script !== scripts[0]
            || record.scriptSrc !== scripts[0].src)) record = null;
        // Leave naturally completed tokens intact, including while awaiting
        // a provider result. Native submission serializes this field.
        if ((!record || !record.used) && input.value) return invalid();
        if (!record) record = {id: 'avr-recaptcha-' + (++sequence), form,
            widget, input, anchor, anchorSrc: anchor.src, sitekey, size,
            script: scripts[0], scriptSrc: scripts[0].src, used: false};
        return {document: documentId, id: record.id, url: location.href,
            kind: 'recaptcha_v2', page: false, sitekey, used: record.used,
            user_agent: navigator.userAgent};
    };
    Object.defineProperty(window, config.key, {value: {
        read,
        apply: (document, id, token) => {
            const current = read();
            if (!current || current.ambiguous || current.used
                || document !== documentId || id !== current.id) {
                return 'stale';
            }
            record.used = true;
            record.input.value = token;
            record.input.dispatchEvent(new Event('input', {bubbles: true}));
            record.input.dispatchEvent(new Event('change', {bubbles: true}));
            return 'applied';
        }
    }});
})"""
