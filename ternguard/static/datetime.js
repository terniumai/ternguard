// Shared date and time display for server pages and the operator bundle.
// Stored values stay UTC ISO 8601; only the text a person reads is local.
(function (root) {
  "use strict";
  if (root.TernGuardTime) return;

  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
  var MINUTE = 60, HOUR = 3600, DAY = 86400;

  function parse(value) {
    if (value === null || value === undefined || value === "") return null;
    if (typeof value === "number" || value instanceof Date) {
      var moment = new Date(value);
      return isNaN(moment.getTime()) ? null : moment;
    }
    var text = String(value).trim();
    // A timestamp without an offset was stored as UTC.
    if (/T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(text)) text += "Z";
    var date = new Date(DATE_ONLY.test(text) ? text + "T00:00:00Z" : text);
    return isNaN(date.getTime()) ? null : date;
  }

  // Calendar fields in the viewer's zone, or in timeZone when given.
  function fields(date, timeZone) {
    var parts = {};
    new Intl.DateTimeFormat("en-GB", {
      timeZone: timeZone, hourCycle: "h23", timeZoneName: "short",
      year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
    }).formatToParts(date).forEach(function (part) { parts[part.type] = part.value; });
    return parts;
  }

  function dateText(parts) {
    return Number(parts.day) + " " + MONTHS[Number(parts.month) - 1] + " " + parts.year;
  }

  function timeText(parts) {
    return parts.hour + ":" + parts.minute;
  }

  function zonedFields(value, options) {
    var date = parse(value);
    if (!date) return null;
    // A bare date names a calendar day, so it is not moved between zones.
    var zone = DATE_ONLY.test(String(value).trim()) ? "UTC" : options && options.timeZone;
    return fields(date, zone);
  }

  function formatDate(value, options) {
    var parts = zonedFields(value, options);
    return parts ? dateText(parts) : null;
  }

  function formatDateTime(value, options) {
    var parts = zonedFields(value, options);
    if (!parts) return null;
    var text = dateText(parts) + ", " + timeText(parts);
    return options && options.zone ? text + " " + parts.timeZoneName : text;
  }

  function formatTime(value, options) {
    var parts = zonedFields(value, options);
    if (!parts) return null;
    return options && options.zone ? timeText(parts) + " " + parts.timeZoneName : timeText(parts);
  }

  /** Exact moment with its zone, for tooltips. */
  function formatExact(value, options) {
    if (DATE_ONLY.test(String(value).trim())) return formatDate(value);
    var parts = zonedFields(value, options);
    if (!parts) return null;
    return dateText(parts) + ", " + timeText(parts) + ":" + parts.second + " " + parts.timeZoneName;
  }

  function count(n, unit) {
    return n + " " + unit + (n === 1 ? "" : "s");
  }

  function formatRelative(value, options) {
    var date = parse(value);
    if (!date) return null;
    var now = options && options.now !== undefined ? Number(options.now) : Date.now();
    var seconds = Math.round((now - date.getTime()) / 1000);
    var future = seconds < 0;
    var span = Math.abs(seconds);
    if (span < 45) return "Just now";
    var amount;
    if (span < HOUR) amount = count(Math.max(1, Math.round(span / MINUTE)), "minute");
    else if (span < DAY) amount = count(Math.round(span / HOUR), "hour");
    else if (span < 7 * DAY) amount = count(Math.round(span / DAY), "day");
    else return formatDate(value, options);
    return future ? "in " + amount : amount + " ago";
  }

  /** "Last updated 10 seconds ago" for a live view that refreshed at the given moment. */
  function formatUpdated(value, options) {
    var date = parse(value);
    if (!date) return null;
    var now = options && options.now !== undefined ? Number(options.now) : Date.now();
    var seconds = Math.max(0, Math.floor((now - date.getTime()) / 1000));
    if (seconds < 5) return "Last updated just now";
    if (seconds < MINUTE) return "Last updated " + count(seconds, "second") + " ago";
    return "Last updated " + formatRelative(value, options).toLowerCase();
  }

  var FORMATS = {
    date: formatDate, datetime: formatDateTime, time: formatTime, relative: formatRelative, updated: formatUpdated,
  };

  function format(value, style, options) {
    return (FORMATS[style] || formatDateTime)(value, options);
  }

  // Server pages render UTC text in <time data-format>; rewrite it in the viewer's zone.
  function enhance(scope) {
    var nodes = (scope || document).querySelectorAll("time[data-format]");
    Array.prototype.forEach.call(nodes, function (node) {
      var value = node.getAttribute("datetime");
      var text = format(value, node.getAttribute("data-format"), { zone: node.hasAttribute("data-zone") });
      if (!text) return;
      node.textContent = text;
      node.title = formatExact(value);
    });
  }

  root.TernGuardTime = {
    parse: parse, format: format, formatDate: formatDate, formatDateTime: formatDateTime, formatTime: formatTime,
    formatExact: formatExact, formatRelative: formatRelative, formatUpdated: formatUpdated, enhance: enhance,
  };

  if (typeof document !== "undefined" && document.documentElement.hasAttribute("data-local-times")) {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { enhance(); });
    else enhance();
    setInterval(function () {
      if (!document.hidden && document.querySelector('time[data-format="relative"]')) enhance();
    }, 30000);
  }
})(typeof window !== "undefined" ? window : globalThis);
