/* =========================================================================
   First script on every page (loaded in <head>, before the page is drawn).
   - Light / dark theme, without a flash of the wrong colours.
   - Small actions that used to be written inside the HTML (onclick="..."),
     which the pages' security policy (Content-Security-Policy) now blocks:
       data-print           click = print the page
       data-reload          click = reload the page
       data-remove-on-error image that fails to load is removed
       data-no-submit       form that never submits (handled by its own script)
       data-no-menu         no right-click menu (e.g. lightbox images)
   ========================================================================= */
document.documentElement.classList.add('js');
(function () {
    var t = null;
    try { t = localStorage.getItem('theme'); } catch (e) {}
    if (!t) t = window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', t);

    var match = function (el, sel) { return el && el.closest ? el.closest(sel) : null; };
    document.addEventListener('click', function (e) {
        if (match(e.target, '[data-print]')) { e.preventDefault(); window.print(); }
        else if (match(e.target, '[data-reload]')) { e.preventDefault(); location.reload(); }
    });
    document.addEventListener('submit', function (e) { if (match(e.target, 'form[data-no-submit]')) e.preventDefault(); });
    document.addEventListener('contextmenu', function (e) { if (match(e.target, '[data-no-menu]')) e.preventDefault(); });
    // Image errors don't bubble, so listen while they travel down (capture)
    document.addEventListener('error', function (e) {
        var el = e.target;
        if (el && el.tagName === 'IMG' && el.hasAttribute('data-remove-on-error')) el.remove();
    }, true);
})();
