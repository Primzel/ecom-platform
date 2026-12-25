// My themes: while an upload is queued or processing, ask for its status every few seconds and reload when it is done.
(function () {
    'use strict';
    var rows = document.querySelectorAll('[data-job-status-url]');
    if (!rows.length) {
        return;
    }
    var tries = 0;
    var maxTries = 200;

    function poll() {
        tries += 1;
        var requests = Array.prototype.map.call(rows, function (row) {
            return fetch(row.getAttribute('data-job-status-url'), {
                credentials: 'same-origin',
                headers: {'Accept': 'application/json'}
            }).then(function (response) {
                return response.ok ? response.json() : null;
            }).catch(function () {
                return null;
            });
        });
        Promise.all(requests).then(function (results) {
            var finished = results.some(function (result) {
                return result && result.status !== 'queued' && result.status !== 'processing';
            });
            if (finished) {
                window.location.reload();
            } else if (tries < maxTries) {
                window.setTimeout(poll, 3000);
            }
        });
    }

    window.setTimeout(poll, 3000);
}());
