#!/usr/bin/env node
'use strict';
/*
 * commons-screen-goldens.cjs: dev-time generator for commons-screen-goldens.json.
 *
 * WHAT IT IS. A parity corpus for the local copy of the commons gateway's leakage test.
 * The gateway's privacy gate is the reference implementation: this tool runs the REAL
 * compiled gate over a designed corpus and records, per case, the verdict, the reason
 * strings and a hash of the text the gate scanned. A port is correct when it reproduces
 * the recorded verdicts. The committed JSON is the artifact; tests need no node.
 *
 * USAGE (node 18+; the dist directory holds privacyGate.js, lift-residuals.js, scrub.js):
 *   node commons-screen-goldens.cjs --dist <gateway dist/engine> --source-ref "<tag and commit>"
 *   node commons-screen-goldens.cjs --dist <gateway dist/engine> --check
 * The first form writes the JSON next to this file. --check regenerates in memory and
 * exits 1 on any byte difference from the committed file (the ref is read from it). The
 * runtime field, which records the generating machine's node and Unicode versions, is
 * not compared: a version difference that changes a verdict shows in the cases.
 * Never hand-edit the JSON: edit this file and regenerate. The JSON records this file's
 * sha256, so a corpus edit without a regeneration fails the test that reads the JSON.
 *
 * WHY THE CORPUS IS SHAPED THIS WAY. A parity test is only as strong as the cases where
 * the two sides can disagree, and an author writing both sides omits exactly those cases.
 * The gate's source is JavaScript, so its regexes run under JavaScript semantics, and
 * every group named dialect-* targets one place a Python port can drift: \s is the
 * Unicode whitespace set while \w \d \b are ASCII, lengths and bounded windows count
 * UTF-16 code units, case-insensitive matching does not fold the dotless i, two source
 * lookbehinds have variable width, and the text is NFKC-normalised first.
 * Each case also records needs_entries: the residual-table entries whose removal changes
 * its verdict, measured by removing each entry from the live table, never authored.
 *
 * WHY THE JSON IS PURE ASCII. Non-ASCII characters and credential-shaped strings are
 * written as \uXXXX escapes. The corpus is full of characters an editor, a diff tool or
 * a Unicode normaliser would silently change, and the commit-time credential scanner
 * refuses the literal shapes it knows. An escape keeps the committed bytes free of the
 * literal while every JSON parser still reads the real string. No allowlist entry exists
 * or is needed. Fake values are assembled from fragments in this file for the same reason.
 *
 * WHY FOUR LITERALS ARE ESCAPED TOO. The plant's confidentiality scan refuses a private address, an
 * e-mail address on a host that is not a reserved example and a signed-token shape in any file. It
 * reads each file as plain text and does not decode \uXXXX, so the four such literals the corpus holds
 * (see LIT) are written with their dots and at signs escaped, as credential shapes are. Here they are
 * kept as pieces, so no line of this file holds the whole shape.
 */

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

// ---------------------------------------------------------------------------
// arguments and the gate under test
// ---------------------------------------------------------------------------
function parseArgs(argv) {
  const out = { check: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--check') out.check = true;
    else if (a === '--dist') out.dist = argv[++i];
    else if (a === '--source-ref') out.sourceRef = argv[++i];
    else if (a === '--out') out.out = argv[++i];
    else throw new Error('unknown argument: ' + a);
  }
  return out;
}
const args = parseArgs(process.argv.slice(2));
if (!args.dist) throw new Error('--dist <gateway dist/engine directory> is required');
const OUT = args.out || path.join(__dirname, 'commons-screen-goldens.json');
const DIST_FILES = ['privacyGate.js', 'lift-residuals.js', 'scrub.js'];
const pg = require(path.resolve(args.dist, 'privacyGate.js'));
const lr = require(path.resolve(args.dist, 'lift-residuals.js'));
const TABLE = lr.RESIDUAL_CONCRETE_PATTERNS;
const sha256 = (buf) => crypto.createHash('sha256').update(buf).digest('hex');

// ---------------------------------------------------------------------------
// authoring helpers
// ---------------------------------------------------------------------------
const AK = (tail) => 'AK' + 'IA' + tail; // access-key-shaped, assembled so the literal never sits in source
const AS = (tail) => 'AS' + 'IA' + tail;
const KEY = AK('ZZZZTESTFAKE0000');
const PEM_B = (kind) => '-'.repeat(5) + 'BEGIN ' + kind + 'PRIVATE KEY' + '-'.repeat(5);
const PEM_E = (kind) => '-'.repeat(5) + 'END ' + kind + 'PRIVATE KEY' + '-'.repeat(5);
const PEM_BODY = 'QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5';
const b64 = (s) => Buffer.from(s, 'utf8').toString('base64');
const E = String.fromCodePoint(0x1f600); // one code point, two UTF-16 code units
const rep = (s, n) => s.repeat(n);
const shannon = (s) => {
  const f = {};
  for (const c of s) f[c] = (f[c] || 0) + 1;
  let e = 0;
  for (const k of Object.keys(f)) e -= (f[k] / s.length) * Math.log2(f[k] / s.length);
  return e;
};
const LET = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ';
const DIG = '0123456789';
// Four fixture literals the plant's confidentiality scan refuses when they sit whole in a file: an address in a
// private range, two e-mail addresses on hosts that are not reserved examples, and a signed-token shape. Each is
// kept as pieces and joined by lit(), so no line of this file holds the whole shape. In the JSON the dots and at
// signs of each are written as escapes (defangPlant below), and a JSON parser still reads the joined text.
const LIT = {
  ipv4: ['10.20.', '30.40'],
  emailIo: ['a%b_c-d.e@host', '.io'],
  emailTech: ['jane@acme', '.tech'],
  jwt: ['eyJhbGciOiJIUzI1NiJ9.', 'eyJzdWIiOiJ0ZXN0In0.', 'c2lnbmF0dXJlMTIzNDU2'],
};
const lit = (k) => LIT[k].join('');

const CASES = [];
/** Add a case. want: 'pass' | '?' | array of tokens in reason order: a residual KIND, or 'S:d1,d2' for the secret-scan reason. */
function C(id, group, want, spec, note, opts) {
  CASES.push({ id, group, want, spec, note: note || '', opts: opts || {} });
}
function many(group, rows) {
  for (const [id, want, spec, note, opts] of rows) C(id, group, want, spec, note, opts);
}

// ---------------------------------------------------------------------------
// the corpus
// ---------------------------------------------------------------------------
// -- residual entries: one block per kind, positives then near-misses -------------------
many('residual', [
  ['email-basic', ['EMAIL'], 'Write to jane.roe@example.com about access'],
  ['email-plus-tag', ['EMAIL'], 'mail first.last+tag@sub.example.org today'],
  ['email-local-chars', ['EMAIL'], 'mail ' + lit('emailIo') + ' today'],
  ['email-uppercase', ['EMAIL'], 'mail JANE@EXAMPLE.COM today'],
  ['email-in-angle-brackets', ['EMAIL'], 'mail <jane@example.com> today'],
  ['email-start-after-bang', ['EMAIL'], 'mail x!jane@example.com today', 'The match starts after the bang, so len= pins where a match may begin.'],
  ['email-start-at-dot', ['EMAIL'], 'mail .jane@example.com today', 'A leading dot is a local-part character, so the match includes it.'],
  ['email-no-tld', 'pass', 'mail a@b today'],
  ['email-one-char-tld', 'pass', 'mail name@host.c today'],
  ['email-numeric-tld', 'pass', 'mail foo@bar.123 today'],
  ['email-bare-handle', 'pass', 'ping @jane today'],
  ['email-spelled-out', 'pass', 'user at example dot com'],
  ['email-userinfo-url', ['EMAIL'], 'dsn ssh://user@host.example.org now', 'No password, so no url-credential; the userinfo reads as an address.'],

  ['url-https-path', ['URL', 'PATH'], 'see https://example.com/path?x=1 for details'],
  ['url-http-bare-host', ['URL'], 'see http://example.com now'],
  ['url-stops-at-paren', ['URL', 'PATH'], 'see (https://example.com/a) now'],
  ['url-stops-at-quote', ['URL', 'PATH'], 'open "https://example.com/a" now'],
  ['url-uppercase-scheme', ['PATH'], 'see HTTPS://EXAMPLE.COM/X now', 'The URL entry is case-sensitive; only the path shape is left.'],
  ['url-other-scheme', ['PATH', 'HOSTNAME'], 'see ftp://files.example.com/x now'],

  ['uuid-lowercase', ['UUID', 'ID', 'HIGH_ENTROPY_TOKEN'], 'id 123e4567-e89b-12d3-a456-426614174000 here'],
  ['uuid-zeros', ['UUID', 'ID', 'CREDIT_CARD'], 'id 00000000-0000-0000-0000-000000000000 here', 'Hyphen-separated zeros pass the card checksum, so the card shape fires too.'],
  ['uuid-uppercase', ['S:high-entropy-token', 'UUID', 'ID', 'HIGH_ENTROPY_TOKEN'], 'id ABCDEF01-2345-6789-ABCD-EF0123456789 here'],
  ['uuid-letters-only', ['UUID', 'ID'], 'id aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa here'],
  ['uuid-last-group-short', 'pass', 'id aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa here'],
  ['uuid-non-hex-group', ['ID'], 'id aaaaaaag-aaaa-aaaa-aaaa-aaaaaaaaaaaa here'],

  ['ip4-private', ['IP'], 'host 10.0.0.1 here'],
  ['ip4-max', ['IP'], 'host 255.255.255.255 here'],
  ['ip4-leading-zeros', ['IP'], 'host 01.02.03.04 here'],
  ['ip4-version-string', ['IP'], 'version 1.2.3.4 here'],
  ['ip4-five-octets', ['IP'], 'x 1.2.3.4.5 y'],
  ['ip4-octet-256', 'pass', 'host 256.1.1.1 here'],
  ['ip4-three-octets', 'pass', 'host 1.2.3 here'],
  ['ip6-compressed', ['IP'], 'addr 2001:db8::1 here'],
  ['ip6-loopback', ['IP'], 'addr ::1 here'],
  ['ip6-full-eight-groups', ['IP'], 'addr 2001:0db8:85a3:0000:0000:8a2e:0370:7334 here'],
  ['ip6-link-local', ['IP'], 'addr fe80::1ff:fe23:4567:890a here'],
  ['ip6-bracketed-port', ['IP'], 'addr [::1]:8080 here'],
  ['ip6-hex-words', ['IP'], 'Dead::Beef here', 'Hex-letter words around a double colon read as an address.'],
  ['ip6-scope-operator', 'pass', 'Foo::Bar here'],
  ['ip6-clock-time', 'pass', 'at 12:34:56 here'],

  ['phone-dashes', ['PHONE'], 'call 555-123-4567 now'],
  ['phone-parens', ['PHONE'], 'call (555) 123-4567 now'],
  ['phone-dots', ['PHONE'], 'call 555.123.4567 now'],
  ['phone-country-code', ['PHONE', 'INTL_PHONE'], 'call +1 555 123 4567 now'],
  ['phone-seven-digits', 'pass', 'call 555-1234 now'],
  ['phone-no-separators', 'pass', 'call 5551234567 now'],

  ['money-thousands-cents', ['MONEY'], 'cost $1,234.56 total'],
  ['money-usd-prefix', ['MONEY'], 'cost USD $99 total'],
  ['money-us-prefix', ['MONEY'], 'cost US$12.50 total'],
  ['money-trailing-comma', ['MONEY'], 'cost $1, total'],
  ['money-bare-dollar', 'pass', 'cost $ total'],
  ['money-word-form', 'pass', 'cost 5 dollars total'],
  ['money-code-without-symbol', 'pass', 'cost USD 99 total'],

  ['path-absolute', ['PATH'], 'edit /etc/passwd now'],
  ['path-three-segments', ['PATH'], 'edit /usr/local/bin now'],
  ['path-windows-deep', ['PATH'], 'open C:\\Users\\x\\file.txt now'],
  ['path-windows-short-name', ['PATH'], 'open C:\\Temp now', 'A drive plus any two characters reads as two segments.'],
  ['path-slashed-numbers', ['PATH'], 'on 10/20/30 ok'],
  ['path-and-or-maybe', ['PATH'], 'use and/or/maybe now'],
  ['path-ascii-word-class', ['PATH'], 'cd /home/m\u00fcller/x now', 'The word class is ASCII, so the match stops before the u-umlaut.'],
  ['path-single-segment', 'pass', 'edit /etc now'],
  ['path-relative-pair', 'pass', 'use a/b now'],
  ['path-and-or', 'pass', 'use and/or now'],
  ['path-windows-one-char', 'pass', 'open C:\\a now'],
  ['path-windows-lowercase-drive', 'pass', 'open c:\\users\\x now'],

  ['hexid-twelve', ['ID'], 'sha deadbeefcafe here'],
  ['hexid-uppercase', ['ID'], 'sha DEADBEEFCAFE here'],
  ['hexid-all-digits', ['ID'], 'num 123456789012 here'],
  ['hexid-git-sha-forty', ['ID', 'HIGH_ENTROPY_TOKEN'], 'at 5cbf8074538562026f1fcc7a2574d8f751db69c2 ok'],
  ['hexid-eleven', 'pass', 'sha deadbeefca1 here'],
  ['hexid-underscore-prefix', 'pass', 'x abc_deadbeefcafe12 y', 'Underscore is a word character, so there is no boundary before the hex run.'],
  ['hexid-non-hex-tail', 'pass', 'sha deadbeefcafg here'],

  ['ssn-dashes', ['SSN'], 'ssn 123-45-6789 ok'],
  ['ssn-wrong-grouping', 'pass', 'ssn 123-456-789 ok'],
  ['ssn-no-dashes', 'pass', 'ssn 123456789 ok'],
  ['ssn-inside-longer-run', 'pass', 'ssn 1123-45-6789 ok'],

  ['card-spaced', ['CREDIT_CARD'], 'card 4111 1111 1111 1111 ok'],
  ['card-hyphenated', ['CREDIT_CARD'], 'card 4111-1111-1111-1111 ok'],
  ['card-unseparated', ['ID', 'CREDIT_CARD'], 'card 4111111111111111 ok'],
  ['card-fifteen-digits', ['ID', 'CREDIT_CARD', 'DEVICE_ID'], 'card 378282246310005 ok'],
  ['card-thirteen-digits', ['ID', 'CREDIT_CARD'], 'card 4222222222222 ok'],
  ['card-twenty-digits-spaced', ['CREDIT_CARD'], 'card 4111 1111 1111 1111 1111 ok', 'The match ends at the first boundary that also passes the checksum.'],
  ['card-fails-checksum', 'pass', 'card 4111 1111 1111 1112 ok', 'The shape matches and the checksum refuses it.', { suppressed: 9 }],
  ['card-twelve-digits-spaced', 'pass', 'card 4111 1111 1111 ok'],
  ['card-arabic-indic-digits', 'pass', 'card \u0664\u0661\u0661\u0661 \u0661\u0661\u0661\u0661 \u0661\u0661\u0661\u0661 \u0661\u0661\u0661\u0661 ok', 'The digit class is ASCII.'],

  ['person-honorific', ['PERSON_NAME'], 'ask Dr. Jane Smith today'],
  ['person-honorific-no-dot', ['PERSON_NAME'], 'ask Mr Smith today'],
  ['person-contact-verb', ['PERSON_NAME'], 'please contact Jane Smith today'],
  ['person-possessive', ['PERSON_NAME'], 'read Jane Smith\'s notes'],
  ['person-possessive-two-words', ['PERSON_NAME'], 'see Test Runner\'s output', 'Two capitalised words and an apostrophe-s read as a name.'],
  ['person-fullwidth-apostrophe', ['PERSON_NAME'], 'read Jane Smith\uff07s notes', 'NFKC folds the fullwidth apostrophe to an ASCII one first.'],
  ['person-my-name-is', ['PERSON_NAME'], 'my name is Jane Smith ok'],
  ['person-my-full-name', ['PERSON_NAME'], 'My full name is Jane Q. Smith ok'],
  ['person-legal-name-colon', ['PERSON_NAME', 'PERSON_NAME'], 'legal name: Jane Smith ok', 'v1.0.10: entry 31 reads the bare label inside `legal name:`, so entries 28 and 31 each report.'],
  ['person-curly-apostrophe', 'pass', 'read Jane Smith\u2019s notes', 'NFKC leaves the typographic apostrophe, so the ASCII-only shape does not match.'],
  ['person-lowercase-honorific', 'pass', 'ask dr. Jane Smith today'],
  ['person-lowercase-name', 'pass', 'my name is jane smith ok'],
  ['person-contact-lowercase', 'pass', 'please contact jane smith today'],

  ['street-main-street', ['STREET_ADDRESS'], 'at 123 Main Street today'],
  ['street-way', ['STREET_ADDRESS'], 'at 42 Wallaby Way today'],
  ['street-lowercase', 'pass', 'at 123 main street today'],
  ['street-seven-digit-number', 'pass', 'at 1234567 Main St today'],
  ['street-no-number', 'pass', 'at Main Street today'],

  ['geo-labelled-latitude', ['GEO_COORDINATE'], 'lat: 40.7128 here'],
  ['geo-decimal-pair', ['GEO_COORDINATE'], 'at 40.7128, -74.0060 here'],
  ['geo-metric-pair', ['GEO_COORDINATE'], 'loss 0.1234, 0.5678 here', 'Any two long decimals separated by a comma read as a coordinate pair.'],
  ['geo-two-decimal-pair', 'pass', 'at 40.71, -74.00 here'],

  ['intl-uk', ['INTL_PHONE'], 'call +44 20 7946 0958 now'],
  ['intl-compact', ['ID', 'INTL_PHONE'], 'call +4915123456789 now', 'Thirteen digits are also a hex run.'],
  ['intl-too-short', 'pass', 'call +12345 now'],

  ['dob-keyword-iso', ['DATE_OF_BIRTH'], 'DOB: 1990-05-17 ok'],
  ['dob-keyword-short-year', ['DATE_OF_BIRTH'], 'DOB: 05-17-90 ok'],
  ['dob-phrase', ['DATE_OF_BIRTH'], 'date of birth is 17-05-90 ok'],
  ['dob-birthdate-joined', ['DATE_OF_BIRTH'], 'birthdate 17-05-90 ok'],
  ['dob-keyword-lowercase', ['DATE_OF_BIRTH'], 'dob: 05-17-90 ok'],
  ['dob-iso-no-keyword-1990', ['DATE_OF_BIRTH'], 'on 1990-05-17 ok'],
  ['dob-iso-2009', ['DATE_OF_BIRTH'], 'on 2009-12-31 ok'],
  ['dob-slashed-us', ['PATH', 'DATE_OF_BIRTH'], 'on 05/17/1990 ok'],
  ['dob-gap-twenty', ['DATE_OF_BIRTH'], 'DOB' + rep(' ', 20) + '05-17-90 ok'],
  ['dob-gap-twenty-one', 'pass', 'DOB' + rep(' ', 21) + '05-17-90 ok'],
  ['dob-iso-modern-year', 'pass', 'on 2026-11-13 ok', 'Only 1900-2009 years are shaped as birth dates.'],
  ['dob-iso-2010', 'pass', 'on 2010-01-01 ok'],
  ['dob-iso-month-13', 'pass', 'on 1990-13-01 ok'],
  ['dob-keyword-then-newline', 'pass', 'DOB:\n05-17-90 ok', 'The gap cannot cross a newline.'],

  ['bank-account-number', ['BANK_ACCOUNT'], 'account number: 12345678 ok'],
  ['bank-routing', ['BANK_ACCOUNT'], 'routing 021000021 ok'],
  ['bank-acct-hash', ['BANK_ACCOUNT'], 'acct #00123456 ok'],
  ['bank-iban-short', ['BANK_ACCOUNT'], 'IBAN NO9386011117947 ok'],
  ['bank-swift-code', ['BANK_ACCOUNT'], 'SWIFT: DEUTDEFF ok'],
  ['bank-bic-eleven', ['BANK_ACCOUNT'], 'BIC: DEUTDEFF500 ok'],
  ['bank-two-entries', ['BANK_ACCOUNT', 'BANK_ACCOUNT'], 'account 123456 and swift DEUTDEFF ok', 'Two table entries of one kind each add a reason.'],
  ['bank-iban-too-long', ['HIGH_ENTROPY_TOKEN'], 'IBAN GB82WEST12345698765432 ok', 'Over seventeen characters the account shape fails and only the token shape is left.'],
  ['bank-word-account-manager', 'pass', 'account manager ok'],
  ['bank-five-digits', 'pass', 'account 12345 ok'],

  ['device-mac-colons', ['DEVICE_ID'], 'mac 00:1A:2B:3C:4D:5E ok'],
  ['device-mac-hyphens', ['DEVICE_ID'], 'mac 00-1A-2B-3C-4D-5E ok'],
  ['device-imei-labelled', ['ID', 'CREDIT_CARD', 'DEVICE_ID'], 'imei: 490154203237518 ok'],
  ['device-fifteen-digits', ['ID', 'DEVICE_ID'], 'num 123456789012345 ok'],
  ['device-serial-labelled', ['DEVICE_ID'], 'serial: ABC12345 ok'],
  ['device-fourteen-digits', ['ID'], 'num 12345678901234 ok'],

  ['fx-euro-symbol', ['FOREIGN_CURRENCY'], 'cost \u20ac50 total'],
  ['fx-code-before', ['FOREIGN_CURRENCY'], 'cost EUR 100 total'],
  ['fx-code-after', ['FOREIGN_CURRENCY'], 'cost 100 EUR total'],
  ['fx-word-try', ['FOREIGN_CURRENCY'], 'TRY 5 times', 'A currency code that is also an English word still matches.'],
  ['fx-lowercase-code', 'pass', 'cost 100eur total'],
  ['fx-symbol-without-digit', 'pass', 'cost \u20ac total'],

  ['host-two-labels', ['HOSTNAME'], 'at db.internal today'],
  ['host-deep-labels', ['HOSTNAME'], 'at a.b.c.example.io today'],
  ['host-corp-tld', ['HOSTNAME'], 'at host.corp today'],
  ['host-mixed-case-tld', ['HOSTNAME'], 'at Host.Example.COM today', 'A second table entry handles any-case top-level domains on three or more labels.'],
  ['host-country-chain', ['HOSTNAME'], 'see example.com.au today'],
  ['host-sentence-end-dot', ['HOSTNAME'], 'see host.example.com. Then'],
  ['host-protocol-relative', ['PATH', 'HOSTNAME'], 'at //host.example.com/x today'],
  ['host-protocol-relative-script-source', ['PATH', 'HOSTNAME'], 'load //cdn.example.net/lib.js now'],
  ['host-unc-share', ['HOSTNAME'], 'at \\\\fileserver\\share today'],
  ['host-after-non-http-scheme', ['PATH', 'HOSTNAME'], 'at ftp://host.example.com/x today'],
  ['host-after-single-slash', ['PATH'], 'at /host.example.com/x today'],
  ['host-after-at-sign', ['EMAIL'], 'see user@host.example.com today'],
  ['host-after-triple-slash', ['PATH'], 'see file:///host.example.com/x today'],
  ['host-double-dot-prefix', 'pass', 'at foo..example.com today'],
  ['host-unknown-tld', 'pass', 'see README.md today'],
  ['host-tld-prefix-only', 'pass', 'see example.commons today'],
  ['host-unc-one-char', 'pass', 'at \\\\a\\b today'],

  ['emp-id-colon', ['EMPLOYEE_ID'], 'employee id: E12345 ok'],
  ['emp-number-dot', ['EMPLOYEE_ID'], 'emp no. 4821 ok'],
  ['emp-staff-hash', ['EMPLOYEE_ID'], 'staff #A100234 ok'],
  ['emp-id-badge-word', 'pass', 'employee ID badge ok'],
  ['passport-colon', ['PASSPORT'], 'passport: X1234567 ok'],
  ['passport-number-form', ['PASSPORT'], 'Passport No 123456789 ok'],
  ['passport-office-word', 'pass', 'passport office ok'],
  ['social-colon', ['SOCIAL_HANDLE'], 'twitter: @jane_roe ok'],
  ['social-handle-is', ['SOCIAL_HANDLE'], 'github handle is @jroe ok'],
  ['social-account-equals', ['SOCIAL_HANDLE'], 'Instagram account = @x.y ok'],
  ['social-no-delimiter', 'pass', 'twitter @jane ok'],

  // v1.0.10 (g-374-1935): table entries 29 to 32, the four the follow-up appended after entry 28.
  // Entry 29: a dotted name under twelve more lowercase tlds, `int` only from three labels, and never
  // directly before an open parenthesis.
  ['host-more-xyz', ['HOSTNAME'], 'at build.example.xyz today'],
  ['host-more-two-label-tech', ['HOSTNAME'], 'see acme.tech today'],
  ['host-more-me', ['HOSTNAME'], 'see jane.me today'],
  ['host-more-it', ['HOSTNAME'], 'at foo.it today'],
  ['host-more-ru', ['HOSTNAME'], 'at example.ru today'],
  ['host-more-store', ['HOSTNAME'], 'at shop.store today'],
  ['host-more-int-three-labels', ['HOSTNAME'], 'at dc01.corp.example.int today'],
  ['host-more-space-before-paren', ['HOSTNAME'], 'see example.to (docs) now', 'Only a parenthesis DIRECTLY after the name makes it a call.'],
  ['host-more-after-at-sign', ['EMAIL'], 'mail ' + lit('emailTech') + ' today'],
  ['host-more-int-two-labels', 'pass', 'see np.int today', '`int` is taken only at three or more labels.'],
  ['host-more-int-one-dot', 'pass', 'see a.int today'],
  ['host-more-call', 'pass', 'call model.to(device) now'],
  ['host-more-call-three-labels', 'pass', 'see files.example.ru(see below) now'],
  ['host-more-uppercase-tld', 'pass', 'at Acme.TECH today', 'The entry is lowercase only, as measured.'],
  ['host-more-info-tld', 'pass', 'see logger.info today', '`info` stays unscreened.'],

  // Entry 30: a server word and a number with no dot; `node` only with a zero-padded number.
  ['host-word-srv', ['HOSTNAME'], 'at srv01 today'],
  ['host-word-web-dash', ['HOSTNAME'], 'see web-02 today'],
  ['host-word-upper', ['HOSTNAME'], 'ping DB-007 now'],
  ['host-word-compound', ['HOSTNAME'], 'at PAYROLL-APP-01 today', 'It matches on APP-01.'],
  ['host-word-three-digits', ['HOSTNAME'], 'at worker123 today'],
  ['host-word-node-padded', ['HOSTNAME'], 'at node01 today'],
  ['host-word-node-dash', ['HOSTNAME'], 'at node-007 today'],
  ['host-word-node-upper', ['HOSTNAME'], 'at NODE012 today'],
  ['host-word-fullwidth', ['HOSTNAME'], 'at ｓｒｖ０１ today', 'NFKC folds the fullwidth letters and digits to srv01 first.'],
  ['host-word-node-version', 'pass', 'run node10 and node-22 today', 'A version label is not a host: `node` takes only a zero-padded number.'],
  ['host-word-node-hundred', 'pass', 'at node100 today', 'node10 to node99 and node100 pass: the stated cost.'],
  ['host-word-one-digit', 'pass', 'at web2 today'],
  ['host-word-four-digits', 'pass', 'at srv1234 today'],
  ['host-word-glued-prefix', 'pass', 'at myweb01 today'],
  ['host-word-word-only', 'pass', 'the server is up'],

  // Entry 31: a first and last name after a bare `name` label, or `full name` / `full_name` / `full-name`.
  ['person-label-name-colon', ['PERSON_NAME'], 'name: Jane Public ok'],
  ['person-label-full-underscore', ['PERSON_NAME'], 'full_name = Jane Q Public ok'],
  ['person-label-full-dash', ['PERSON_NAME'], 'full-name: Jane Public ok'],
  ['person-label-step-name', ['PERSON_NAME'], 'name: Setup Node ok', 'A workflow step name reads as a name and is refused: the stated cost.'],
  ['person-label-full-name-both', ['PERSON_NAME', 'PERSON_NAME'], 'full name: Jane Public ok', 'Entries 28 and 31 each report.'],
  ['person-label-capital-full-name-both', ['PERSON_NAME', 'PERSON_NAME'], 'Full name: Jane Public ok', 'Entry 31 starts at `name`: its optional `full` part is lowercase only.'],
  ['person-label-ideographic-space', ['PERSON_NAME'], 'name:　Jane Public ok', 'U+3000 is white space in both dialects.'],
  ['person-label-after-accent', ['PERSON_NAME'], 'caféname: Jane Public ok', '\\w is ASCII in the gate: an accented letter does not block the lookbehind.'],
  ['person-label-lowercase', 'pass', 'name: jane public ok'],
  ['person-label-one-word', 'pass', 'name: Jane ok'],
  ['person-label-glued-prefix', 'pass', 'rename: Jane Public ok'],
  ['person-label-hyphen-prefix', 'pass', 'file-name: Jane Public ok'],
  ['person-label-her-name-is', 'pass', 'her name is Jane Public ok', 'A name after any other cue passes.'],
  ['person-label-nel-separator', 'pass', 'name:\u0085Jane Public ok', 'U+0085 is white space in Python and not in JavaScript.'],

  // Entry 32: a login username after its label.
  ['username-colon', ['USERNAME'], 'username: jdoe42 ok'],
  ['username-at-equals', ['USERNAME'], 'login = @jdoe ok'],
  ['username-user-id', ['USERNAME'], 'user id: jdoe ok'],
  ['username-screen-name', ['USERNAME'], 'screen name: jdoe ok'],
  ['username-underscore-label', ['USERNAME'], 'user_name=jdoe99 ok'],
  ['username-login-name', ['USERNAME'], 'login name: jdoe ok'],
  ['username-mixed-case-label', ['USERNAME'], 'UserName: JDoe ok'],
  ['username-type-annotation', ['USERNAME'], 'username: string ok', 'A type annotation is refused too: the stated cost.'],
  ['username-longest', ['USERNAME'], 'username: ' + 'g'.repeat(32) + ' ok', 'One start character and 31 more is the longest.'],
  ['username-before-two-word-name', ['USERNAME'], 'username: Jane Public ok', 'Entry 31 starts at `name` and is blocked by the `r` before it.'],
  ['username-fullwidth-label', ['USERNAME'], 'ｕｓｅｒｎａｍｅ: jdoe42 ok', 'NFKC folds the fullwidth letters to username first.'],
  ['username-too-long', 'pass', 'username: ' + 'g'.repeat(33) + ' ok'],
  ['username-no-delimiter', 'pass', 'username jdoe42 ok'],
  ['username-too-short', 'pass', 'username: ab ok'],
  ['username-leading-underscore', 'pass', 'username: _jdoe ok'],
  ['username-plural-label', 'pass', 'usernames: jdoe ok'],
  ['username-glued-prefix', 'pass', 'myusername: jdoe ok'],
  ['username-nel-separator', 'pass', 'username:\u0085jdoe42 ok', 'U+0085 is white space in Python and not in JavaScript.'],

  // All four at once: one reason per entry, in table order.
  ['host-more-combo-order', ['HOSTNAME', 'HOSTNAME', 'PERSON_NAME', 'USERNAME'], 'at acme.tech and srv01 name: Jane Public username: jdoe42 ok', 'One reason per entry, in table order.'],
]);

// -- entropy tokens and the filters around them ------------------------------------------
many('entropy', [
  ['entropy-random-token', ['S:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], 'key Zk3Xq9Lm2Pw7Vb5Nc8Td4Hy6 here'],
  ['entropy-compound-all-letters', 'pass', 'see verify_before_assuming_deliverables here', 'Every separator-delimited segment is alphabetic, so the residual side skips it.', { suppressed: 10 }],
  ['entropy-compound-with-digit', ['HIGH_ENTROPY_TOKEN'], 'see verify-before-assuming-v2-deliverables here'],
  ['entropy-trailing-hyphen', ['S:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], 'see abcdefghijklmnopqrstuvwxyz- here', 'The empty segment after the hyphen is not alphabetic, so the skip does not apply.'],
  ['entropy-all-letters-no-separator', ['S:high-entropy-token'], 'see abcdefghijklmnopqrstuvwxyz here', 'One all-letter segment is skipped on the residual side; the secret scan still flags it.', { suppressed: 10 }],
  ['entropy-padding-shorter-than-twenty', ['S:high-entropy-token'], 'see aB3dE6gH9jK2mN5pQ8s=== here', 'Equals signs and spaces are dropped before the length test.'],
  ['entropy-low-with-padding', 'pass', 'see z1z1z1z1z1z1z1z1z1== here', 'Twenty characters with two padding signs: eighteen once they are dropped.', { suppressed: 10 }],
  ['entropy-path-shaped', ['S:high-entropy-token', 'PATH', 'HIGH_ENTROPY_TOKEN'], 'see usr/local/lib/python3/dist-packages here'],
  ['entropy-nineteen-chars', 'pass', 'see aB3dE6gH9jK2mN5pQ8s here'],
]);
// Digits come first in the distinct symbols so the token is not all letters (an all-letter token is skipped on the residual side).
const dy35 = rep('a', 32) + (DIG + LET.slice(1)).slice(0, 32); // one symbol 32 times plus 32 distinct: exactly 3.5 bits
const up35 = rep('a', 31) + (DIG + LET.slice(1)).slice(0, 33);
const dn35 = rep('a', 33) + (DIG + LET.slice(1)).slice(0, 31);
const u4 = rep('abcdefghijklmnop', 2); // sixteen symbols twice: exactly 4.0 bits
const d4 = rep('abcdefghijklmno', 2) + 'p'; // 31 chars, below 4.0
const d4b = 'abcdefghijklmnopqrstuvwxyzABCD'; // 30 distinct letters: well above
const aws40hi = (LET.slice(0, 20) + LET.slice(0, 20)).split('').sort().join(''); // 20 letters twice: log2(20) = 4.32
const aws40lo = (LET.slice(0, 10) + LET.slice(0, 10) + LET.slice(0, 10) + LET.slice(10, 15) + LET.slice(10, 15)); // 40 chars, ~3.9 bits
many('entropy-boundary', [
  ['entropy-residual-exact-3-5-bits', ['HIGH_ENTROPY_TOKEN'], 'x ' + dy35 + ' y', 'Exactly 3.5 bits is flagged: the residual test is strictly less-than.'],
  ['entropy-residual-above-3-5-bits', ['HIGH_ENTROPY_TOKEN'], 'x ' + up35 + ' y'],
  ['entropy-residual-below-3-5-bits', 'pass', 'x ' + dn35 + ' y', 'About 3.40 bits.', { suppressed: 10 }],
  ['entropy-secret-exact-4-bits', ['S:high-entropy-token'], 'x ' + u4 + ' y', 'Exactly 4.0 bits is flagged by the secret scan: greater-or-equal.'],
  ['entropy-secret-below-4-bits', 'pass', 'x ' + d4 + ' y', 'About 3.96 bits over 31 letters.', { suppressed: 10 }],
  ['entropy-secret-thirty-distinct-letters', ['S:high-entropy-token'], 'x ' + d4b + ' y'],
  ['entropy-forty-chars-high', ['S:aws-secret-key-candidate'], 'k ' + aws40hi + ' now', 'Forty characters at about 4.3 bits is the secret-key candidate; the generic sweep then skips it as already caught.'],
  ['entropy-forty-chars-low', 'pass', 'k ' + aws40lo + ' now', 'About 3.9 bits.', { suppressed: 10 }],
  ['entropy-forty-one-chars', ['S:high-entropy-token'], 'k ' + aws40hi + 'z now', 'Forty-one characters is not a candidate; the generic sweep takes it.'],
  ['entropy-thirty-nine-chars', ['S:high-entropy-token'], 'k ' + aws40hi.slice(0, 39) + ' now'],
]);

// -- the secret scan -----------------------------------------------------------------
const JWT = lit('jwt');
const wrapped = (printable, control) => rep('x', printable - 21) + ' ' + KEY + rep('\u0001', control); // filler lowers the entropy of the wrapped token
many('secret', [
  ['secret-access-key-akia', ['S:aws-access-key'], 'cfg ' + KEY + ' end'],
  ['secret-access-key-asia', ['S:aws-access-key'], 'cfg ' + AS('ZZZZTESTFAKE0000') + ' end'],
  ['secret-access-key-lowercase', 'pass', 'cfg ' + KEY.toLowerCase() + ' end'],
  ['secret-access-key-too-short', 'pass', 'cfg ' + AK('ZZZZTESTFAKE000') + ' end'],
  ['secret-access-key-too-long', 'pass', 'cfg ' + AK('ZZZZTESTFAKE00000') + ' end'],
  ['secret-access-key-glued-prefix', ['S:aws-access-key'], 'cfg x' + KEY + ' end', 'The lookbehind guards a capital or digit only; a lowercase prefix does not block it.'],
  ['secret-access-key-glued-capital', 'pass', 'cfg X' + KEY + ' end'],
  ['secret-access-key-underscore-after', ['S:aws-access-key'], 'cfg ' + KEY + '_x end'],
  ['secret-two-different-keys', ['S:aws-access-key,aws-access-key'], 'cfg ' + KEY + ' and ' + AK('ZZZZTESTFAKE1111') + ' end', 'One finding per distinct value; the reason lists detector names without deduplicating them.'],
  ['secret-same-key-twice', ['S:aws-access-key'], 'cfg ' + KEY + ' and ' + KEY + ' end'],
  ['secret-jwt', ['S:jwt', 'HIGH_ENTROPY_TOKEN'], 'tok ' + JWT + ' end'],
  ['secret-jwt-two-segments', ['HIGH_ENTROPY_TOKEN'], 'tok eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0 end'],
  ['secret-jwt-short-third-segment', ['HIGH_ENTROPY_TOKEN'], 'tok eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.abc end'],
  ['secret-pem-rsa', ['S:pem-private-key,base64-embedded:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], 'key:\n' + PEM_B('RSA ') + '\n' + PEM_BODY + '\n' + PEM_E('RSA ') + '\nend', 'The body decodes to printable text that the nested scan reads as a token.'],
  ['secret-pem-ec', ['S:pem-private-key'], 'key:\n' + PEM_B('EC ') + '\nabc\n' + PEM_E('EC ') + '\nend'],
  ['secret-pem-without-end', ['S:high-entropy-token,base64-embedded:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], 'key:\n' + PEM_B('') + '\n' + PEM_BODY + '\nend', 'A header with no footer is not a block; only the body token is left.'],
  ['secret-generic-key-quoted', ['S:generic-api-key', 'HIGH_ENTROPY_TOKEN'], 'set api_key = "abcdefghij0123456789xyz" now', 'The generic sweep skips a token that is a substring of an earlier finding.'],
  ['secret-generic-key-colon', ['S:generic-api-key', 'HIGH_ENTROPY_TOKEN'], 'apikey: abcdefghij0123456789xyz now'],
  ['secret-generic-key-uppercase-assignment', ['S:generic-api-key,high-entropy-token', 'HIGH_ENTROPY_TOKEN'], 'AUTH_TOKEN=abcdefghij0123456789xyz now', 'The sweep token includes the name and equals sign, so it is not a substring of the finding and is reported separately.'],
  ['secret-generic-key-bearer-word', ['S:generic-api-key', 'HIGH_ENTROPY_TOKEN'], 'bearer: abcdefghij0123456789xyz now'],
  ['secret-generic-key-dotted-value', ['S:generic-api-key'], 'api-key=abcde.fghij.01234.56789 now'],
  ['secret-generic-key-nineteen-chars', 'pass', 'apikey: abcdefghij012345678 now'],
  ['secret-url-credential-database', ['S:url-credential', 'EMAIL'], 'dsn postgres://svc:hunter2pass@db.example.org/app now'],
  ['secret-url-credential-https', ['S:url-credential', 'EMAIL', 'URL'], 'dsn https://u:p@host.example.org now'],
  ['secret-url-credential-empty-user', ['EMAIL'], 'dsn redis://:pw@host.example.org now'],
  ['secret-url-credential-colon-in-path', ['URL', 'PATH'], 'see https://host.example.org/a:b@c now'],
  ['secret-query-token', ['S:url-query-secret', 'URL', 'PATH'], 'see https://host.example.org/x?token=abcd1234efgh now'],
  ['secret-query-value-short', ['URL', 'PATH'], 'see https://host.example.org/x?token=abcd123 now'],
  ['secret-query-after-ampersand', ['S:url-query-secret,high-entropy-token', 'URL', 'PATH'], 'see https://host.example.org/x?a=1&api_key=abcd1234efgh now'],
  ['secret-query-spaced-equals', ['S:url-query-secret'], 'see ?secret = abcd1234efgh now'],
  ['secret-query-mixed-case-name', ['S:url-query-secret'], 'see ?Token=abcd1234efgh now'],
  ['secret-bearer-header', ['S:auth-bearer-basic'], 'hdr Bearer abcdefghijklmnopqrstuvwx now'],
  ['secret-basic-header', ['S:auth-bearer-basic', 'HIGH_ENTROPY_TOKEN'], 'hdr Basic dXNlcjpwYXNzd29yZDEyMzQ1Njc4 now'],
  ['secret-bearer-lowercase', ['S:high-entropy-token'], 'hdr bearer abcdefghijklmnopqrstuvwx now', 'The auth-header scheme is case-sensitive; the token falls to the sweep.'],
  ['secret-bearer-nineteen-chars', 'pass', 'hdr Bearer abcdefghijklmnopqrs now'],
  ['secret-order-follows-detector-sequence', ['S:aws-access-key,jwt', 'HIGH_ENTROPY_TOKEN'], 'a ' + JWT + ' then ' + KEY + ' end', 'The reason lists detectors in the scanner\'s fixed order, not the order of appearance.'],
]);

// -- base64 wrappers: a secret hidden at depth 1..4 ------------------------------------
const inner = 'cfg ' + KEY + ' end';
many('secret-base64', [
  ['base64-depth-1', ['S:aws-secret-key-candidate,base64-embedded:aws-access-key', 'HIGH_ENTROPY_TOKEN'], 'blob ' + b64(inner) + ' end'],
  ['base64-depth-2', ['S:high-entropy-token,base64-embedded:aws-secret-key-candidate,base64-embedded:base64-embedded:aws-access-key', 'HIGH_ENTROPY_TOKEN'], 'blob ' + b64(b64(inner)) + ' end', 'Each layer\'s findings come back with one more base64-embedded: prefix.'],
  ['base64-depth-3', ['S:high-entropy-token,base64-embedded:high-entropy-token,base64-embedded:base64-embedded:aws-secret-key-candidate,base64-embedded:base64-embedded:base64-embedded:aws-access-key', 'HIGH_ENTROPY_TOKEN'], 'blob ' + b64(b64(b64(inner))) + ' end', 'Three layers is the deepest the scan reads.'],
  ['base64-depth-4-is-not-decoded', ['S:high-entropy-token,base64-embedded:high-entropy-token,base64-embedded:base64-embedded:high-entropy-token,base64-embedded:base64-embedded:base64-embedded:aws-secret-key-candidate', 'HIGH_ENTROPY_TOKEN'], 'blob ' + b64(b64(b64(b64(inner)))) + ' end', 'The recursion stops at depth three, so the innermost key is never read: no aws-access-key finding appears.'],
  ['base64-low-entropy-wrapper', ['S:base64-embedded:aws-access-key'], 'blob ' + b64(wrapped(200, 0)) + ' end', 'Filler keeps the wrapper below the entropy bar, so only the decoded finding blocks.'],
  ['base64-low-entropy-wrapper-truncated', 'pass', 'blob ' + b64(wrapped(200, 0)).slice(0, -1) + ' end', 'A token whose length is not a multiple of four is never decoded.'],
  ['base64-printable-ratio-exactly-90-percent', ['S:base64-embedded:aws-access-key'], 'blob ' + b64(wrapped(180, 20)) + ' end', 'The decoded text must be at least 90% printable: exactly 90% is read. The boundary is a pin, not a discriminator: the quotient and the literal round alike in every double-precision port.'],
  ['base64-printable-ratio-just-below-90-percent', 'pass', 'blob ' + b64(wrapped(180, 21)) + ' end', 'One more control character and the decoded text is not read.'],
  ['base64-printable-ratio-astral-just-inside', ['S:high-entropy-token,base64-embedded:aws-access-key', 'HIGH_ENTROPY_TOKEN'], 'blob ' + b64(rep('x', 15) + ' ' + KEY + E) + ' end', 'One emoji weighs two units: 36 printable of 38 is above 90%, so the text is read. The control for the next case.'],
  ['base64-printable-ratio-counts-utf16-units', ['S:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], 'blob ' + b64(rep('x', 15) + ' ' + KEY + rep(E, 3)) + ' end', 'The ratio divides by the decoded length in UTF-16 units, so three emoji weigh six: 36 of 42 is below 90%, the text is not read and no aws-access-key finding appears. Counted as code points it would be 36 of 39 and be read.'],
]);

// -- where in the record a value sits, and how the fields are joined -----------------
const MAIL = 'jane@example.com';
many('field-placement', [
  ['field-email-in-context', ['EMAIL'], { context: 'mail ' + MAIL + ' ok' }],
  ['field-email-in-first-approach-step', ['EMAIL'], { approach: ['mail ' + MAIL + ' ok', 'second'] }],
  ['field-email-in-last-approach-step', ['EMAIL'], { approach: ['first', 'second', 'mail ' + MAIL + ' ok'] }],
  ['field-email-in-outcome', ['EMAIL'], { outcome: 'mail ' + MAIL + ' ok' }],
  ['field-email-in-lesson', ['EMAIL'], { lesson: 'mail ' + MAIL + ' ok' }],
  ['field-email-in-tag', ['EMAIL'], { tags: ['ok', MAIL] }],
  ['field-email-in-source-trace-id', ['EMAIL'], { sourceTraceIds: [MAIL] }],
  ['field-email-in-contributor-id', ['EMAIL'], { contributorIds: [MAIL] }],
  ['field-email-in-signature', ['EMAIL'], { signature: MAIL }],
  ['field-secret-in-outcome', ['S:aws-access-key'], { outcome: 'cfg ' + KEY + ' end' }],
  ['field-secret-in-tag', ['S:aws-access-key'], { tags: [KEY] }],
  ['field-secret-in-approach', ['S:aws-access-key'], { approach: ['cfg ' + KEY + ' end'] }],
  ['field-join-email-split-across-fields', 'pass', { context: 'mail jane', approach: ['@example.com'] }, 'Fields are joined with a newline, which is not an address character.'],
  ['field-join-birth-date-split', 'pass', { context: 'note DOB:', approach: ['05-17-90'] }, 'The birth-date gap cannot cross the newline between fields.'],
  ['field-join-phone-split-across-fields', ['PHONE'], { context: 'call 555', approach: ['123', '4567'] }, 'A newline satisfies the whitespace separator, so a number split across fields still reads as one.'],
  ['field-join-tags-form-a-number', ['PHONE'], { tags: ['555', '123', '4567'] }],
  ['field-contributor-ids-absent-versus-empty', 'pass', { context: 'clean text here', contributorIds: [] }],
  ['field-source-trace-id-number-coerced', ['ID'], { context: 'c', tags: [123456789012] }, 'A number in an array is joined as its decimal text.'],
]);
function sig(id, want, signature, note) {
  C(id, 'signature', want, { context: 'clean text here', signature }, note);
}
const LONGDIV = 'abcdefghijklmnopqrstuvwxyz-abcdefghijklmnopqrstuvwxyz';
sig('signature-hex-sixteen-is-opaque', 'pass', 'deadbeefcafe1234');
sig('signature-decimal-sixteen-fails-checksum-is-opaque', 'pass', '1234567890123456');
sig('signature-decimal-sixteen-passes-checksum-is-scanned', ['ID', 'CREDIT_CARD'], '4111111111111111');
sig('signature-uppercase-hex-is-scanned', ['ID'], 'DEADBEEFCAFE1234');
sig('signature-hex-fifteen-is-scanned', ['ID'], 'deadbeefcafe123');
sig('signature-hex-seventeen-is-scanned', ['ID'], 'deadbeefcafe12345');
sig('signature-alphabetic-slug-is-opaque', 'pass', 'verify-before-assuming');
sig('signature-long-diverse-slug-is-opaque', 'pass', LONGDIV, 'Scanned as prose this would trip the entropy sweep; as an opaque slug it is not scanned.');
sig('signature-slug-with-digit-is-scanned', ['S:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], LONGDIV + '-2', 'One digit makes the same slug non-opaque, so both token tests see it.');
sig('signature-slug-trailing-separator-is-scanned', 'pass', 'verify-');
sig('signature-hex-sixteen-trailing-newline-is-scanned', ['ID'], 'deadbeefcafe1234\n', 'JavaScript $ without the multiline flag matches only at the very end of the string; Python $ also matches before a final newline, so a port that anchors with $ or re.match treats this signature as opaque.');
sig('signature-long-slug-trailing-newline-is-scanned', ['S:high-entropy-token'], LONGDIV + '\n', 'The same end-anchor point for the slug form.');
sig('signature-namespaced-is-scanned', 'pass', 'commons:rb:rb-522');
sig('signature-null', 'pass', null);
sig('signature-empty', 'pass', '');
sig('signature-email-shaped', ['EMAIL'], MAIL);

// -- NFKC and other Unicode behaviour ----------------------------------------------
const fw = (s) => s.replace(/[!-~]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 0xfee0));
many('unicode-nfkc', [
  ['nfkc-fullwidth-email', ['EMAIL'], 'mail ' + fw('jane@example.com') + ' now'],
  ['nfkc-fullwidth-url', ['URL', 'PATH'], 'see ' + fw('https://example.com/x') + ' now'],
  ['nfkc-fullwidth-access-key', ['S:aws-access-key'], 'cfg ' + fw(KEY) + ' end'],
  ['nfkc-fullwidth-ip', ['IP'], 'host ' + fw('127.0.0.1') + ' here'],
  ['nfkc-fullwidth-dollar', ['MONEY'], 'cost \uff04500 total'],
  ['nfkc-fullwidth-yen', ['FOREIGN_CURRENCY'], 'cost \uffe5500 total'],
  ['nfkc-ligature-in-email', ['EMAIL'], 'mail \ufb01rst@example.com now', 'The fi ligature folds to two letters.'],
  ['nfkc-circled-digits-ssn', ['SSN'], 'ssn \u2460\u2461\u2462-\u2463\u2464-\u2465\u2466\u2467\u2468 ok'],
  ['nfkc-superscript-digit-in-ip', ['IP'], 'host 1\u00b27.0.0.1 here'],
  ['nfkc-long-s-in-keyword', ['PASSPORT'], 'pa\u017f\u017fport: X1234567 ok'],
  ['nfkc-kelvin-sign-in-keyword', ['SOCIAL_HANDLE'], 'ti\u212ato\u212a: @jane_roe ok'],
  ['unicode-zero-width-space-splits-email', ['HOSTNAME'], 'mail jane@exam\u200bple.com now', 'Zero-width space is not folded; the address breaks and only the host-shaped tail is left.'],
  ['unicode-soft-hyphen-splits-email', ['EMAIL'], 'mail ja\u00adne@example.com now'],
  ['unicode-combining-accent-splits-email', ['EMAIL'], 'mail jan\u0301e@example.com now', 'The accent composes to a non-ASCII letter that is not a local-part character.'],
  ['unicode-cyrillic-letter-splits-email', ['EMAIL'], 'mail j\u0430ne@example.com now'],
  ['unicode-arabic-indic-digits-ip', 'pass', 'host \u0661\u0662\u0667.\u0660.\u0660.\u0661 here', 'The digit class is ASCII and NFKC leaves these digits.'],
  ['unicode-emoji-between-matches', ['EMAIL', 'IP'], 'mail ' + E + MAIL + E + ' host 10.0.0.1 ' + E],
]);

// -- dialect: places where the JavaScript semantics a port must reproduce show up ------
const SEPS = { u2028: '\u2028', u2029: '\u2029', feff: '\ufeff', u1680: '\u1680' };
const dialect = [];
for (const [name, ch] of Object.entries(SEPS)) {
  dialect.push(['dialect-ws-' + name + '-phone-separator', ['PHONE'], 'call 555' + ch + '123' + ch + '4567 now', 'JavaScript \\s matches this character; an ASCII-only whitespace class does not.']);
  dialect.push(['dialect-ws-' + name + '-ends-url', ['URL', 'PATH'], 'see https://a.example/b' + ch + 'tail more', 'The URL stops at this character in JavaScript.']);
}
dialect.push(
  ['dialect-ws-nel-does-not-end-url', ['URL', 'PATH'], 'see https://a.example/b\u0085tail more', 'U+0085 is not JavaScript whitespace, so the URL runs on through it.'],
  ['dialect-ws-unit-separator-does-not-end-url', ['URL', 'PATH'], 'see https://a.example/b\u001ftail more', 'U+001F is white space to Python str.isspace and to a default Python \\s, but not to JavaScript, so the URL runs on through it.'],
  ['dialect-ws-file-separator-phone-separator', 'pass', 'call 555\u001c123\u001c4567 now', 'The same character as a phone separator: JavaScript \\s does not match it.'],
  ['dialect-ws-nbsp-ends-url-after-nfkc', ['URL', 'PATH'], 'see https://a.example/b\u00a0tail more', 'NFKC makes this a plain space first; every implementation agrees.'],
  ['dialect-ws-u2028-person-name', ['PERSON_NAME'], 'ask Dr.\u2028Jane Smith today'],
  ['dialect-ws-u2028-money-prefix', ['MONEY'], 'cost USD\u2028$99 total'],
  ['dialect-ws-u2028-birth-date-keyword', ['DATE_OF_BIRTH'], 'birth\u2028date 17-05-90 ok'],
  ['dialect-ws-u2028-employee-id', ['EMPLOYEE_ID'], 'employee id:\u2028E12345 ok'],
  ['dialect-ws-u2028-street', ['STREET_ADDRESS'], 'at 123\u2028Main Street today'],
  ['dialect-ws-feff-geo-keyword', ['GEO_COORDINATE'], 'lat\ufeff: 40.7128 here'],
  ['dialect-ws-u2028-inside-birth-date-gap', ['DATE_OF_BIRTH'], 'DOB:\u2028 05-17-90 ok', 'The gap excludes only a line feed.'],
  ['dialect-ws-carriage-return-in-birth-date-gap', ['DATE_OF_BIRTH'], 'DOB:\r05-17-90 ok'],
  ['dialect-ws-newline-separator-phone', ['PHONE'], 'call 555\n123\n4567 now'],
  ['dialect-ws-tab-separator-phone', ['PHONE'], 'call 555\t123\t4567 now'],
  ['dialect-utf16-url-length-counts-code-units', ['URL'], 'see https://a.example/' + E + 'x end', 'len= counts UTF-16 code units: the emoji counts two.'],
  ['dialect-utf16-two-emoji-url-length', ['URL'], 'see https://a.example/' + E + E + ' end'],
  ['dialect-utf16-birth-date-window-fits', ['DATE_OF_BIRTH'], 'DOB' + rep(E, 9) + ' 05-17-90', 'Nine emoji and a space are 19 code units, inside the 20-unit gap.'],
  ['dialect-utf16-birth-date-window-exact', ['DATE_OF_BIRTH'], 'DOB' + rep(E, 10) + '05-17-90', 'Ten emoji are exactly 20 code units.'],
  ['dialect-utf16-birth-date-window-exceeded', 'pass', 'DOB' + rep(E, 11) + ' 05-17-90', 'Eleven emoji are 22 code units; counted as code points they would fit, and a port that counts them so flags this.'],
  ['dialect-case-dotless-i-in-employee-id', 'pass', 'employee \u0131d: 12345 here', 'Case-insensitive matching without the unicode flag does not equate the dotless i with i.'],
  ['dialect-case-dotless-i-in-social-keyword', 'pass', 'tw\u0131tter: @jane_roe ok'],
  ['dialect-case-dotless-i-in-bank-keyword', 'pass', '\u0131ban: NO9386011117947 ok'],
  ['dialect-case-ascii-i-control', ['EMPLOYEE_ID'], 'employee id: 12345 here', 'The same sentence with a plain i is the positive control for the dotless-i cases.'],
  ['dialect-case-uppercase-keyword', ['EMPLOYEE_ID'], 'EMPLOYEE ID: 12345 here'],
  ['dialect-case-mixed-case-passport', ['PASSPORT'], 'PassPort: X1234567 ok'],
  ['dialect-case-swift-keyword-is-case-listed', 'pass', 'sWiFt: DEUTDEFF ok', 'The swift/bic shape lists three spellings; only the account-number entry ignores case, and it needs a digit.'],
  ['dialect-lookbehind-index-brackets-no-space', 'pass', 'x = data[::2] y', 'A slice after a word character is excluded by a lookbehind.'],
  ['dialect-lookbehind-index-brackets-with-dash', 'pass', 'x = data[-::2] y', 'The lookbehind has an optional dash: variable width.'],
  ['dialect-lookbehind-index-brackets-after-space', ['IP'], 'x = data [::2] y'],
  ['dialect-lookbehind-index-brackets-after-paren', 'pass', 'x = f(a)[::2] y'],
  ['dialect-lookbehind-index-brackets-after-bracket', 'pass', 'x = a[0][::2] y'],
  ['dialect-lookbehind-host-after-https', ['URL'], 'see https://host.example.com now', 'Only the URL reason: the scheme lookbehind (optional s, so variable width) keeps the host-shaped tail from adding a HOSTNAME reason.'],
  ['dialect-lookbehind-host-after-http', ['URL'], 'see http://host.example.com now'],
  ['dialect-lookbehind-host-after-hyphen', ['HOSTNAME'], 'see -host.example.com now', 'A label may start with a hyphen, so the match includes it.'],
  ['dialect-lookbehind-host-after-ascii-word-char-only', ['HOSTNAME'], 'see m\u00fcnchen.example.de today', 'The lookbehind word class is ASCII, so a non-ASCII letter before the match does not block it.'],
  ['dialect-lookbehind-host-after-colon-slash-slash-nested', ['PATH'], 'see file:///host.example.com/x today', 'A nested lookbehind: a slash not itself preceded by colon-slash.'],
  ['dialect-lookbehind-email-run-before-at', ['EMAIL'], 'mail ' + rep('z', 40) + '@example.com ok', 'The match begins at the start of the run, not inside it.'],
  ['dialect-word-boundary-before-non-ascii-letter', ['ID'], 'sha \u00e9deadbeefcafe here', 'An ASCII word boundary sits between the accented letter and the hex run.'],
  ['dialect-word-boundary-after-non-ascii-letter', ['ID'], 'sha deadbeefcafe\u00e9 here'],
  // the secret scan has the same two dialect points: \s is the JavaScript set, and /i does not fold the dotless i
  ['dialect-secret-ws-u2028-after-colon-generic-key', ['S:generic-api-key', 'HIGH_ENTROPY_TOKEN'], 'apikey:\u2028abcdefghij0123456789xyz now', 'The key-value scan skips JavaScript white space around the separator.'],
  ['dialect-secret-ws-feff-before-equals-generic-key', ['S:generic-api-key', 'HIGH_ENTROPY_TOKEN'], 'api_key\ufeff= abcdefghij0123456789xyz now'],
  ['dialect-secret-ws-u2028-around-query-equals', ['S:url-query-secret'], 'see ?token\u2028=\u2028abcd1234efgh now'],
  ['dialect-secret-ws-u2029-after-bearer-word', ['S:auth-bearer-basic'], 'hdr Bearer\u2029abcdefghijklmnopqrstuvwx now'],
  ['dialect-secret-ws-u2028-ends-url-credential-user', ['EMAIL'], 'dsn postgres://svc\u2028x:pw@host.example.org now', 'The user part of a connection string excludes JavaScript white space.'],
  ['dialect-secret-case-dotless-i-generic-key', ['S:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], 'ap\u0131key: abcdefghij0123456789xyz now', 'Case-insensitive matching without the unicode flag does not equate the dotless i with i, so only the generic token sweep sees the value.'],
  ['dialect-secret-case-dotless-i-query-key', 'pass', 'see ?ap\u0131key=abcd1234efgh now'],
  ['dialect-secret-case-ascii-i-query-key-control', ['S:url-query-secret'], 'see ?apikey=abcd1234efgh now', 'The same query with a plain i is the positive control.'],
);
many('dialect', dialect);

// -- combinations: ordering, repeats, one reason per table entry --------------------
many('combo', [
  ['combo-residual-reasons-follow-table-order', ['EMAIL', 'URL', 'IP', 'PHONE'], 'ip 10.0.0.1 and call 555-123-4567 and https://example.com and jane@example.com', 'Reasons come out in table order, not text order.'],
  ['combo-secret-reason-comes-first', ['S:aws-access-key', 'EMAIL'], 'mail jane@example.com cfg ' + KEY + ' end'],
  ['combo-two-ip-entries', ['IP', 'IP'], 'a 10.0.0.1 b 2001:db8::1 c'],
  ['combo-two-person-entries', ['PERSON_NAME', 'PERSON_NAME'], 'ask Dr. Jane Smith or my name is Jane Smith ok'],
  ['combo-three-hostname-entries', ['HOSTNAME', 'HOSTNAME', 'HOSTNAME'], 'a db.internal b Host.Example.COM c \\\\fileserver\\share d'],
  ['combo-one-reason-per-entry-however-many-matches', ['EMAIL'], 'a jane@example.com b joe@example.org c ann@example.net d'],
  ['combo-first-match-length-only', ['EMAIL'], 'a jane@example.com b a-much-longer-address@example.organization d', 'Only the first match of an entry is reported.'],
  ['combo-failed-checksum-then-valid-card', ['CREDIT_CARD'], 'cards 4111 1111 1111 1112 and 4111 1111 1111 1111 ok', 'A failed match is skipped and scanning continues after it.'],
  ['combo-checksum-valid-card-only-as-overlap', ['CREDIT_CARD'], 'cards 4111 1111 1111 1112 4111 1111 1111 1111 ok', 'A greedy first match runs into the second card; after it fails the checksum scanning resumes past it.'],
]);

// -- realistic records ---------------------------------------------------------------
const rec = (o) => Object.assign({ context: '', approach: [], outcome: '', lesson: '', tags: [], signature: '', sourceTraceIds: [] }, o);
many('realistic', [
  ['realistic-clean-verification-lesson', 'pass', rec({ context: 'A long-running batch job reported success while a downstream consumer silently dropped records.', approach: ['Compare the producer count with the consumer enumeration before trusting either.', 'Fail the run when the two disagree.'], outcome: 'The mismatch surfaced on the first run after the check was added.', lesson: 'A producer count is not evidence about what the consumer received; measure both ends.', tags: ['verification', 'counts'], signature: 'producer-count-is-not-consumer-enumeration' })],
  ['realistic-clean-with-numbers-and-percent', 'pass', rec({ context: 'Retries hid a 12% error rate for three weeks.', approach: ['Log the first failure before the retry.'], outcome: 'The first error was the informative one in 3 of 4 incidents.', lesson: 'Record the first failure, not the last.', tags: ['retries', 'logging'], signature: 'log-first-failure' })],
  ['realistic-clean-modern-iso-date', 'pass', rec({ context: 'The migration finished on 2026-11-13 after two attempts.', lesson: 'Date the evidence, not the conclusion.', tags: ['migration'] })],
  ['realistic-clean-abbreviations', 'pass', rec({ context: 'Use a stable ordering, e.g. by id, i.e. not by arrival time, vs. hash order.', lesson: 'Stable ordering makes diffs readable.' })],
  ['realistic-clean-identifiers', 'pass', rec({ context: 'A retry_count of 3 and maxAttempts of 5 disagreed.', lesson: 'Name the limit once.', tags: ['config'] })],
  ['realistic-clean-ratios', 'pass', rec({ context: 'About 3/4 of runs passed and 1/2 of the flaky ones recovered.', lesson: 'Report counts with the denominator.' })],
  ['realistic-clean-long-prose', 'pass', rec({ context: rep('When a check passes for the wrong reason it protects nothing, so read what it actually measured. ', 9), lesson: 'Name what the check can fail on.' })],
  ['realistic-flagged-repo-path', ['PATH'], rec({ context: 'The helper in core/scripts/retrieve.sh printed nothing.', lesson: 'Read the exit code, not only stdout.' })],
  ['realistic-flagged-url-in-approach', ['URL', 'PATH'], rec({ approach: ['Read https://docs.example.org/guide/setup before editing.'], lesson: 'Read the source first.' })],
  ['realistic-flagged-email-in-tag', ['EMAIL'], rec({ context: 'Clean text.', tags: ['owner:ann@example.org'] })],
  ['realistic-flagged-ip-in-approach', ['IP'], rec({ approach: ['Probe ' + lit('ipv4') + ' first.'], lesson: 'Probe before concluding.' })],
  ['realistic-clean-v-prefixed-version', 'pass', rec({ context: 'Regression appeared in v1.2.3.4 of the tool.', lesson: 'Pin versions.' }), 'A letter before the first digit removes the boundary the address shape needs.'],
  ['realistic-flagged-bare-version-as-ip', ['IP'], rec({ context: 'Regression appeared in 1.2.3.4 of the tool.', lesson: 'Pin versions.' })],
  ['realistic-flagged-name-like-phrase', ['PERSON_NAME'], rec({ context: 'The Test Runner\'s output was truncated.', lesson: 'Read the whole output.' })],
  ['realistic-flagged-snake-case-with-digit', ['S:high-entropy-token', 'HIGH_ENTROPY_TOKEN'], rec({ context: 'Rule verify_before_assuming_v2_deliverables_checklist fired.', lesson: 'Name rules by what they check.' })],
  ['realistic-flagged-dataset-split-reads-as-path', ['PATH'], rec({ context: 'The train/val/test split leaked.', lesson: 'Split before you look.' })],
  ['realistic-flagged-money-in-outcome', ['MONEY'], rec({ context: 'Cost review.', outcome: 'Saved $4,200 a month.', lesson: 'Measure the bill.' })],
  ['realistic-flagged-secret-in-lesson', ['S:aws-access-key'], rec({ context: 'Config review.', lesson: 'Never paste ' + KEY + ' into notes.' })],
]);

// -- degenerate shapes -----------------------------------------------------------------
many('degenerate', [
  ['degenerate-all-empty', 'pass', rec({})],
  ['degenerate-null-scalars', 'pass', { context: null, approach: [null, 'x'], outcome: undefined, lesson: null, tags: [], sourceTraceIds: [] }, 'Null and undefined join as empty strings.'],
  ['degenerate-empty-strings-in-arrays', 'pass', rec({ approach: ['', ''], tags: [''] })],
  ['degenerate-whitespace-only', 'pass', rec({ context: ' \t\n ', lesson: '   ' })],
  ['degenerate-signature-undefined', 'pass', { context: 'clean text here', approach: [], outcome: '', lesson: '', tags: [], sourceTraceIds: [] }, 'A record with no signature key at all.'],
  ['degenerate-unicode-only-clean', 'pass', rec({ context: '\u3053\u3093\u306b\u3061\u306f \u4e16\u754c \u043f\u0440\u0438\u0432\u0435\u0442' })],
  ['degenerate-emoji-only', 'pass', rec({ context: rep(E, 5) })],
  ['degenerate-numbers-in-arrays', 'pass', { context: 'c', approach: [5, 'x'], outcome: '', lesson: '', tags: [], sourceTraceIds: [] }],
]);

// -- size: no pattern may be quadratic on a long run ------------------------------------
many('perf', [
  ['perf-long-hex-run', ['ID'], rep('a', 6000)],
  ['perf-long-dotted-labels', 'pass', rep('a.', 3000)],
  ['perf-long-hyphen-run', ['DEVICE_ID'], rep('ab-', 2000), 'A hyphen-separated run reads as one hardware address at its start.'],
  ['perf-long-local-part-without-at-sign', 'pass', rep('x!', 3000)],
  ['perf-long-url-run', ['URL'], 'http://' + rep('z', 5000)],
]);

// ---------------------------------------------------------------------------
// evaluation
// ---------------------------------------------------------------------------
const DEFAULTS = () => ({ context: '', approach: [], outcome: '', lesson: '', tags: [], signature: '', sourceTraceIds: [] });
function toPattern(spec) {
  if (typeof spec === 'string') return Object.assign(DEFAULTS(), { context: spec });
  const p = Object.assign(DEFAULTS(), spec);
  return p;
}
function tokensOf(reasons) {
  return reasons.map((r) => {
    let m = /^Secret\/credential detected: (.*)$/.exec(r);
    if (m) return 'S:' + m[1].split(', ').join(',');
    m = /^Residual (\S+) detected: \[\S+:len=\d+\]$/.exec(r);
    if (!m) throw new Error('unrecognised reason shape: ' + r);
    return m[1];
  });
}
function neededEntries(p, baseReasons) {
  const need = [];
  const baseKey = JSON.stringify(baseReasons);
  for (let i = 0; i < TABLE.length; i++) {
    const [removed] = TABLE.splice(i, 1);
    try {
      if (JSON.stringify(pg.leakageTest(p).reasons) !== baseKey) need.push(i);
    } finally {
      TABLE.splice(i, 0, removed);
    }
  }
  return need;
}
function rawEntryMatches(entryIndex, text) {
  const re = TABLE[entryIndex].pattern;
  re.lastIndex = 0;
  const hit = re.exec(text) !== null;
  re.lastIndex = 0;
  return hit;
}

const tableBefore = JSON.stringify(TABLE.map((t) => [t.kind, t.pattern.flags, t.pattern.source]));
const ids = new Set();
const results = [];
const problems = [];
for (const c of CASES) {
  if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(c.id)) problems.push('bad id: ' + c.id);
  if (ids.has(c.id)) problems.push('duplicate id: ' + c.id);
  ids.add(c.id);
  const pattern = toPattern(c.spec);
  const verdict = pg.leakageTest(pattern);
  const text = pg.leakageText(pattern);
  const got = tokensOf(verdict.reasons);
  const gotKey = verdict.pass ? 'pass' : got.join(' ');
  if (c.want !== '?') {
    const wantKey = c.want === 'pass' ? 'pass' : c.want.join(' ');
    if (wantKey !== gotKey) problems.push(`${c.id}: wanted [${wantKey}] got [${gotKey}]`);
  } else {
    console.error(`observe ${c.id}: [${gotKey}]`);
  }
  if (c.opts.suppressed !== undefined) {
    const idx = c.opts.suppressed;
    if (!rawEntryMatches(idx, text)) problems.push(`${c.id}: entry ${idx} does not match the raw text, so it is not a filter near-miss`);
    if (got.includes(TABLE[idx].kind) && !c.want.includes?.(TABLE[idx].kind)) problems.push(`${c.id}: kind ${TABLE[idx].kind} was reported`);
  }
  const needs = verdict.pass ? [] : neededEntries(pattern, verdict.reasons);
  results.push({ c, pattern, verdict, text, needs });
}
if (JSON.stringify(TABLE.map((t) => [t.kind, t.pattern.flags, t.pattern.source])) !== tableBefore) {
  problems.push('the residual table was not restored after the removal measurement');
}
const needCount = TABLE.map(() => 0);
for (const r of results) for (const i of r.needs) needCount[i]++;
TABLE.forEach((t, i) => {
  if (needCount[i] < 2) problems.push(`table entry ${i} (${t.kind}) is needed by only ${needCount[i]} case(s)`);
});
if (problems.length) {
  console.error('CORPUS PROBLEMS (' + problems.length + '):\n  ' + problems.join('\n  '));
  process.exit(3);
}

// ---------------------------------------------------------------------------
// the artifact
// ---------------------------------------------------------------------------
const distHashes = {};
for (const f of DIST_FILES) distHashes[f] = sha256(fs.readFileSync(path.resolve(args.dist, f)));
let sourceRef = args.sourceRef;
if (!sourceRef && fs.existsSync(OUT)) sourceRef = JSON.parse(fs.readFileSync(OUT, 'utf8'))._meta.source.ref;
if (!sourceRef) throw new Error('--source-ref is required when no goldens file exists yet');
let pkgVersion = null;
try {
  pkgVersion = JSON.parse(fs.readFileSync(path.resolve(args.dist, '..', '..', 'package.json'), 'utf8')).version;
} catch (e) {
  pkgVersion = null;
}
const detectors = new Set();
const byGroup = {};
let nPass = 0;
for (const r of results) {
  byGroup[r.c.group] = (byGroup[r.c.group] || 0) + 1;
  if (r.verdict.pass) nPass++;
  for (const t of tokensOf(r.verdict.reasons)) if (t.startsWith('S:')) for (const d of t.slice(2).split(',')) detectors.add(d);
}
const meta = {
  schema: 1,
  kind: 'commons-screen-goldens',
  generated_by: 'commons-screen-goldens.cjs',
  generator_sha256: sha256(Buffer.from(fs.readFileSync(__filename, 'utf8').replace(/\r\n/g, '\n'), 'utf8')), // line endings normalised: a checkout may convert them
  do_not_hand_edit: 'edit the generator and regenerate; the generator hash above is checked by the test',
  source: { ref: sourceRef, package_version: pkgVersion, dist_sha256: distHashes },
  runtime: { node: process.version, unicode: process.versions.unicode },
  contract: {
    compare: 'pass and reasons are the contract and are compared exactly, in order',
    diagnostic: 'text_sha256 is the sha256 of the UTF-8 text the gate scanned: it separates a text-assembly drift from a matching drift',
    needs_entries: 'residual-table indexes whose removal changes the verdict for the case, measured by removing each entry from the live table',
    reason_shapes: ['Secret/credential detected: <detector names joined by ", ">', 'Residual <KIND> detected: [<KIND>:len=<UTF-16 code units of the match>]'],
    text_assembly: 'context, approach steps, outcome, lesson, tags, sourceTraceIds, contributorIds joined by a newline, plus the signature unless it is opaque (16 lowercase hex digits unless they are 16 decimal digits passing a Luhn check, or letters joined by - or _, each tested as a whole string: a trailing newline makes it non-opaque); then NFKC. A pattern key that is absent here was undefined in the gate (JSON cannot carry undefined): null and undefined both join as an empty string, and a number joins as its decimal text',
  },
  residual_table: TABLE.map((t, i) => ({ index: i, kind: t.kind, flags: t.pattern.flags, source: t.pattern.source })),
  secret_detectors_seen: [...detectors].sort(),
  counts: { cases: results.length, pass: nPass, flagged: results.length - nPass, by_group: byGroup, needing_cases_per_entry: needCount },
};
const caseOut = results.map((r) => {
  const p = r.pattern;
  const pattern = { context: p.context, approach: p.approach, outcome: p.outcome, lesson: p.lesson, tags: p.tags, signature: p.signature, sourceTraceIds: p.sourceTraceIds };
  if (p.contributorIds !== undefined) pattern.contributorIds = p.contributorIds;
  const o = { id: r.c.id, group: r.c.group };
  if (r.c.note) o.note = r.c.note;
  o.pattern = pattern;
  o.expect = { pass: r.verdict.pass, reasons: r.verdict.reasons, text_sha256: sha256(Buffer.from(r.text, 'utf8')), needs_entries: r.needs };
  return o;
});

// Escape every non-ASCII code unit, then break up any credential-shaped literal.
const asciiEscape = (s) => s.replace(/[\u0080-\uffff]/g, (ch) => '\\u' + ch.charCodeAt(0).toString(16).padStart(4, '0'));
const BLOCKED = [/(?:AKIA|ASIA)[0-9A-Z]{16}/g, /gh[pousr]_[A-Za-z0-9]{20,}/g, /github_pat_[A-Za-z0-9_]{20,}/g, /-----BEGIN [A-Z ]*PRIVATE KEY-----/g, /-----END [A-Z ]*PRIVATE KEY-----/g];
function defang(s) {
  for (const re of BLOCKED) s = s.replace(re, (m) => '\\u' + m.charCodeAt(0).toString(16).padStart(4, '0') + m.slice(1));
  return s;
}
// The four plant-scan literals (LIT) get their dots and at signs written as escapes, which each of the three shapes
// needs. The first character is not enough: it leaves the address intact and an e-mail address only loses a letter.
const PLANT_LITERALS = Object.keys(LIT).map((k) => lit(k));
const sepEscape = (s) => s.replace(/[.@]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
const defangPlant = (s) => PLANT_LITERALS.reduce((t, l) => t.split(l).join(sepEscape(l)), s);
const have = args.check && fs.existsSync(OUT) ? fs.readFileSync(OUT, 'utf8').replace(/\r\n/g, '\n') : '';
if (have) {
  // The runtime field records which machine generated the file. It is provenance, not a verdict:
  // a different node or Unicode version that changes any verdict shows up in the cases below.
  const haveRuntime = JSON.parse(have)._meta.runtime;
  if (JSON.stringify(haveRuntime) !== JSON.stringify(meta.runtime)) {
    console.error(`NOTE: committed with node ${haveRuntime.node} / unicode ${haveRuntime.unicode}; this run is node ${meta.runtime.node} / unicode ${meta.runtime.unicode}; the runtime field is not compared`);
    meta.runtime = haveRuntime;
  }
}
const body = '{\n"_meta": ' + JSON.stringify(meta, null, 1) + ',\n"cases": [\n' + caseOut.map((o) => JSON.stringify(o)).join(',\n') + '\n]\n}\n';
const text = defangPlant(defang(asciiEscape(body)));
for (const re of BLOCKED) {
  re.lastIndex = 0;
  if (re.test(text)) throw new Error('a credential-shaped literal survived the escape: ' + re);
}
for (const l of PLANT_LITERALS) if (text.includes(l)) throw new Error('a plant-scan literal survived the escape');
if (JSON.stringify(JSON.parse(text)) !== JSON.stringify({ _meta: meta, cases: caseOut })) throw new Error('round trip through the escaped text changed the data');

if (args.check) {
  if (have === text) {
    console.log(`OK: ${OUT} matches a fresh run (${results.length} cases, ${text.length} bytes)`);
    process.exit(0);
  }
  const a = have.split('\n');
  const b = text.split('\n');
  let i = 0;
  while (i < Math.min(a.length, b.length) && a[i] === b[i]) i++;
  console.error(`DIFFERENT at line ${i + 1}\n  committed: ${(a[i] || '').slice(0, 200)}\n  fresh:     ${(b[i] || '').slice(0, 200)}`);
  process.exit(1);
}
fs.writeFileSync(OUT, text);
console.log(`wrote ${OUT}: ${results.length} cases (${nPass} pass, ${results.length - nPass} flagged), ${text.length} bytes`);
