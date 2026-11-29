(() => {
    if (window.nhpIrdMetrikaInitialized) return;
    const counterId = Number(document.querySelector('script[data-metrika-counter]')?.dataset.metrikaCounter);
    if (!Number.isSafeInteger(counterId) || counterId <= 0) return;
    window.nhpIrdMetrikaInitialized = true;

    window.ym = window.ym || function () {
        (window.ym.a = window.ym.a || []).push(arguments);
    };
    window.ym.l = window.ym.l || Date.now();

    const tagUrl = `https://mc.yandex.ru/metrika/tag.js?id=${counterId}`;
    if (![...document.scripts].some(script => script.src === tagUrl)) {
        const tag = document.createElement('script');
        tag.async = true;
        tag.src = tagUrl;
        document.head.append(tag);
    }

    window.ym(counterId, 'init', {
        ssr: true,
        webvisor: true,
        clickmap: true,
        ecommerce: 'dataLayer',
        accurateTrackBounce: true,
        trackLinks: true,
        defer: true,
        referrer: document.referrer,
        url: window.location.href,
    });

    let lastBody;
    let referer = document.referrer;
    function trackPage() {
        if (lastBody === document.body) return;
        lastBody = document.body;
        const url = window.location.href;
        window.ym(counterId, 'hit', url, {title: document.title, referer});
        referer = url;
    }

    document.addEventListener('turbo:load', trackPage);
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', trackPage, {once: true});
    } else {
        trackPage();
    }
})();
