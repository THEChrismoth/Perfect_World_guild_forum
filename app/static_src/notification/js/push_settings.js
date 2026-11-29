(() => {
    'use strict';

    const settings = document.querySelector('[data-push-settings]');
    if (!settings) return;

    const status = settings.querySelector('[data-push-status]');
    const actions = settings.querySelector('[data-push-actions]');
    const button = settings.querySelector('[data-push-button]');
    const csrfToken = settings.querySelector('[name="csrfmiddlewaretoken"]').value;
    const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent)
        || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    const isInstalled = navigator.standalone || window.matchMedia('(display-mode: standalone)').matches;

    if (isIOS && !isInstalled) {
        status.textContent = 'Сначала добавьте сайт на экран «Домой» и откройте его с иконки.';
        return;
    }
    if (!window.isSecureContext) {
        status.textContent = 'Откройте сайт через HTTPS, чтобы включить пуш-уведомления.';
        return;
    }
    if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
        status.textContent = 'Этот браузер не поддерживает пуш-уведомления сайта.';
        return;
    }

    let registration;
    let subscription;
    let nextAction;
    let busy = false;
    const denied = 'Уведомления заблокированы. Разрешите их в настройках браузера или устройства.';

    function show(message, label, action) {
        status.textContent = message;
        actions.hidden = !action;
        button.textContent = label || '';
        nextAction = action;
    }

    async function send(action, details) {
        const response = await fetch(settings.dataset.subscriptionUrl, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrfToken},
            body: JSON.stringify({action, ...details}),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error);
        return result;
    }

    function applicationServerKey() {
        const key = settings.dataset.publicKey.replace(/-/g, '+').replace(/_/g, '/');
        return Uint8Array.from(atob(key), (character) => character.charCodeAt(0));
    }

    async function activeRegistration() {
        const worker = await navigator.serviceWorker.register(settings.dataset.workerUrl);
        if (worker.active) return worker;

        // ready остаётся в ожидании, если браузеру не удалось активировать скрипт.
        let timeoutId;
        const timeout = new Promise((_, reject) => {
            timeoutId = setTimeout(() => reject(new Error('Push worker activation timed out')), 8000);
        });
        try {
            return await Promise.race([navigator.serviceWorker.ready, timeout]);
        } finally {
            clearTimeout(timeoutId);
        }
    }

    function showEnabled() {
        const message = Notification.permission === 'denied' ? denied : 'Включены на этом устройстве.';
        show(message, 'Выключить уведомления', disable);
    }

    function showDisabled() {
        if (Notification.permission === 'denied') {
            show(denied);
            return;
        }
        show('Выключены для вашего аккаунта на этом устройстве.', 'Включить уведомления', enable);
    }

    async function refresh() {
        registration ??= await activeRegistration();
        subscription = await registration.pushManager.getSubscription();
        if (subscription) {
            const state = await send('status', {endpoint: subscription.endpoint});
            if (state.enabled) {
                showEnabled();
                return;
            }
        }
        showDisabled();
    }

    async function enable() {
        if (subscription) {
            // При смене аккаунта создаём новую подписку после явного согласия.
            if (Notification.permission !== 'granted' && await Notification.requestPermission() !== 'granted') {
                showDisabled();
                return;
            }
            await subscription.unsubscribe();
        }
        subscription = await registration.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: applicationServerKey(),
        });
        const {endpoint, keys} = subscription.toJSON();
        const state = await send('subscribe', {subscription: {endpoint, keys}});
        if (!state.enabled) throw new Error('Push subscription was not saved');
        showEnabled();
    }

    async function disable() {
        const state = await send('unsubscribe', {endpoint: subscription.endpoint});
        if (state.enabled) throw new Error('Push subscription was not removed');
        try {
            await subscription.unsubscribe();
            subscription = null;
        } catch (error) {
            // Доставка остановлена на сервере. Остаток подписки заменится при подключении.
        }
        showDisabled();
    }

    async function run(action) {
        if (busy || !action) return;
        busy = true;
        button.disabled = true;
        try {
            await action();
        } catch (error) {
            if (action === enable && Notification.permission === 'denied') {
                show(denied);
            } else if (error.message === 'device_limit') {
                show('Достигнут предел устройств. Выключите пуши на другом устройстве.', 'Проверить снова', refresh);
            } else if (error.message === 'subscription_conflict') {
                show('Это устройство связано с другим аккаунтом. Повторите подключение.', 'Проверить снова', refresh);
            } else {
                show('Не удалось обновить настройки уведомлений.', 'Проверить снова', refresh);
            }
        } finally {
            busy = false;
            button.disabled = false;
        }
    }

    button.addEventListener('click', () => run(nextAction));
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') run(refresh);
    });
    run(refresh);
})();
