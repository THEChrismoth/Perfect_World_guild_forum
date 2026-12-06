'use strict';

const notificationUrl = new URL('/notifications/', self.location.origin).href;

self.addEventListener('install', (event) => {
    event.waitUntil(self.skipWaiting());
});

self.addEventListener('push', (event) => {
    // Фиксированный текст не раскрывает содержание уведомлений на экране блокировки.
    event.waitUntil(self.registration.showNotification('Новое уведомление', {
        body: 'Откройте сайт гильдии, чтобы посмотреть.',
        icon: '/static/notification/push/icon-192.png',
        tag: 'guild-notification',
    }));
});

self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    event.waitUntil((async () => {
        const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
        const existingWindow = windows.find((window) => window.url === notificationUrl);
        if (existingWindow) {
            const refreshedWindow = await existingWindow.navigate(notificationUrl);
            return (refreshedWindow || existingWindow).focus();
        }
        return self.clients.openWindow(notificationUrl);
    })());
});
