// Synthetic API: reject duplicate installation based on property presence.
window.fixtureApiPreexisting = 'turnstile' in window;
if (window.fixtureApiPreexisting) throw new Error('Duplicate fixture API');
window.turnstile = {
    render() { return 'original-widget'; },
    getResponse() { return ''; }
};
