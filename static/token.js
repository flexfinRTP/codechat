(function () {
    var meta = document.querySelector('meta[name="codechat-token"]');
    var token = meta ? meta.getAttribute("content") || "" : "";
    var originalFetch = window.fetch;
    window.fetch = function (input, init) {
        var url = "";
        if (typeof input === "string") {
            url = input;
        } else if (input && typeof input.url === "string") {
            url = input.url;
        }
        var sameOrigin = false;
        try {
            sameOrigin = new URL(url, window.location.href).origin === window.location.origin;
        } catch (err) {
            sameOrigin = false;
        }
        if (!sameOrigin || !token) {
            return originalFetch.call(this, input, init);
        }
        var nextInit = init ? Object.assign({}, init) : {};
        var sourceHeaders = nextInit.headers;
        if (!sourceHeaders && input && typeof input.headers !== "undefined") {
            sourceHeaders = input.headers;
        }
        var headers = new Headers(sourceHeaders || undefined);
        if (!headers.has("X-CodeChat-Token")) {
            headers.set("X-CodeChat-Token", token);
        }
        nextInit.headers = headers;
        return originalFetch.call(this, input, nextInit);
    };
})();
