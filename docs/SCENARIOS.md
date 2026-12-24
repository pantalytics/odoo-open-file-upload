# Scenarios

One line per scenario: id, who, what, what should happen, how it is covered.
`browser` is `node tools/e2e/run.cjs <id>` (Chromium against a bucket that checks
signatures, clocks, lengths and parts), `http` a test against a real local server
(moto or a server that lies), `unit` a test without one. `✗` is one nobody ran.

## Uploading

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B01 | person | a small file goes in one PUT, private and byte for byte | one PUT, ACL private, stored bytes equal | browser |
| B02 | person | a 3 GB file goes in parts, in order, with no memory or disk for it | 375 parts in order, done | browser |
| B03 | phone | on a phone (390 px): nothing off screen, the upload works | page stays 390 wide, done | browser |
| B04 | person | five files at once, big and small | five objects, five keys | browser |
| B05 | person | a hundred small files | a hundred objects | browser |
| B06 | person | the one-step mode (dragdrop) starts by itself | starts without a button, done | browser |
| B07 | person | a 12 GB file has at most 1000 parts, so a resume sees them all | no more than 1000 parts | browser |

## Names, types and folders

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B10 | person | zero bytes | an object of 0 bytes | browser |
| B11 | person | unicode and emoji in the name, also in parts | done, event and bucket have the same key | browser |
| B12 | person | quotes, &, <b>, %, + and # in the name, also in parts | same | browser |
| B13 | person | right to left in the name, also in parts | same | browser |
| B14 | person | 240 characters in the name, also in parts | name shortened, done | browser |
| B15 | person | a path in the name, also in parts | no path in the key | browser |
| B16 | person | a type that is not ASCII | sent as octet-stream, done | browser |
| B17 | person | the same file twice is one upload | one object, says the file is there already | browser |
| B18 | person | a dropped folder: every file, with its path | relativePath per file in the event | browser |

## The connection

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B20 | person | offline for a while, then back: goes on by itself, nothing twice | says it goes on, does, no part twice | browser |
| B21 | person | the connection breaks in the middle of parts, onLine stays true | done, whole | browser |
| B22 | person | the connection breaks under a single PUT | done, whole | browser |
| B23 | person | our own server restarts during the upload | says it goes on, done, whole | browser |
| B24 | laptop | a laptop asleep past the URLs' lifetime signs again | new URLs, done | browser |
| B25 | laptop | frozen tab (sleep) and back | done, whole | browser |
| B26 | person | never comes back: gives up, says so in plain words, Retry goes on | `unreachable`, plain sentence, Retry keeps the parts | browser |
| B27 | person | a slow bucket (2 s per request) | done | browser |

## The bucket and the clocks

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B30 | person | 503 SlowDown on many parts | waits, done | browser |
| B31 | person | 500 with an HTML body | waits, done | browser |
| B32 | person | 403 for good: refused soon, no bucket detail on screen | `denied` within seconds, no S3 text | browser |
| B33 | person | the bucket is busy when the server asks it | waits, done | browser |
| B34 | person | complete done, its answer lost: done, not sent again | done, one object, no word of failure | browser |
| B35 | person | the unfinished upload is gone from the bucket: starts over once | new upload, once, done | browser |
| B36 | person | the server's clock an hour wrong: refused, plain words | refused, plain sentence | browser |
| B37 | person | the browser's clock ten years wrong does not matter | done: only the server signs | browser |
| B38 | person | parts arriving out of order are joined in order | stored in part order | browser |

## Token and limits

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B40 | person | the token runs out half way; reload, same file: goes on | says reload; then only the missing parts | browser |
| B41 | person | a file over the browser's cap is refused before a byte | nothing sent | browser |
| B42 | person | a file over the server's cap: a sentence, and no retry | `too_large`, a sentence, no retry | browser |
| B43 | person | over the batch's total: a sentence, the product's own if given | `over_budget`, the product's words | browser |

## Leaving, coming back, changing one's mind

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B50 | person | reload half way, same file again: goes on where it was | only the missing parts | browser |
| B51 | person | back and forward half way: the browser asks first | one question, then as B50 | browser |
| B52 | two tabs | a second tab with the same file: two whole uploads, neither broken | two whole objects | browser |
| B53 | person | cancel half way, then again: clean start, nothing left behind | old upload aborted, new one whole | browser |
| B54 | person | pause, wait, go on | done, whole | browser |
| B55 | person | double click on Upload is one upload | one object | browser |
| B56 | person | the file changes during the upload: stops, says so | `file_changed` | browser |
| B57 | person | the file is deleted during the upload | `file_changed` | browser |
| B58 | person | another file of the same name, size and date starts over | new upload, whole; changed in the first, middle or last MB | browser |
| B59 | shared computer | the next person on this computer does not get my upload | new upload under their own prefix | browser |

## Around the drop zone

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B60 | person | resume switched off | starts over, nothing in localStorage | browser |
| B61 | person | storage and locks switched off (private mode): uploads all the same | done | browser |
| B62 | keyboard, screen reader | keyboard alone, and what a screen reader gets | picks, starts and sees the end; labels, live status | browser |
| B63 | person | leaving out a file from the list before the start | only the others are sent | browser |
| B64 | person | after one is done, another in the one-step mode | both done | browser |
| B65 | person | one file fails for good, the others arrive | one error, others done | browser |
| B66 | product | the page takes the drop zone away half way (destroy) | no error, listeners gone | browser |
| B67 | product | giving up, then the page's own new drop zone with the same file goes on | only the missing parts | browser |
| B68 | person | a refused file says why in the one-step mode too | the reason under the drop zone, gone at the next file | browser |
| B69 | product | a product with its own words for a refused file is not doubled | only the product's text | browser |
| B70 | phone | on a phone, a failure of a file with a very long name stays on screen | sentence wraps, page stays 390 wide | browser |
| B71 | product | the drop zone is off the page: the product hears the waiting within seconds | `file-upload:waiting` true, then false, on the element | browser |
| B72 | person | the X on a failed or waiting file takes its line away too | nothing left under the drop zone | browser |
| B73 | person | another file's retry comes after one failed for good | the failure stays readable | unit `test_another_files_retry_does_not_wipe_a_failure` |
| B74 | person | opens the page on plain http | nothing remembered, nothing resumed | unit `test_without_crypto_nothing_is_resumed_or_remembered` |
| B75 | attacker | changes what localStorage remembers | dropped, starts over | unit `test_a_tampered_record_is_dropped` |
| B76 | person | on a slow line the waiting ends when bytes move again, not when they are all there | the message goes while the bytes run, one PUT and parts | browser |
| B77 | product | a page that destroys the drop zone in its error handler keeps the parts | nothing aborted, then only the missing parts | browser |
| B78 | product | a page that destroys the drop zone in its done handler loses nothing | no abort, the object is there | browser |

## Not final, full, and two at once

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| B80 | slow line | the bucket gives up on a starved part (400 RequestTimeout) | goes on, one upload, done | browser |
| B81 | slow line | the same on a single PUT | goes on, done | browser |
| B82 | person | the bucket's disk is full (507) | `storage_full` at once, a sentence; Retry works when there is room | browser |
| B83 | phone | the bucket's quota is used up (403 QuotaExceeded) | same, page fits 390 | browser |
| B84 | person | a PUT arrived, its answer was lost, five times | stored once, counted once | browser |
| B85 | person | the line goes down right after a PUT arrived | done, stored once | browser |
| B86 | person | a lost answer, then the URL ran out | signed again, done; the first copy may stay for the lifecycle rule | browser |
| B87 | person | complete answers 200 with an error in it | asked again, done | browser |
| B88 | two tabs | two files, room for one | the first whole, the second `over_budget`, nothing left over | browser |
| B89 | person | cancel while it waits for the line, then again | clean start | browser |
| B90 | person | pause while it waits for the line, then go on | done, one upload | browser |
| B91 | person | offline before the start | goes by itself once back | browser |
| B92 | person | a damaged link (token) | a sentence at once, no retry, nothing sent | browser |
| B93 | attacker | a script in an SVG, or in a file's name | does not run in the page | browser |
| B94 | person | the file is emptied between choosing and Upload | `file_changed`, nothing stored | browser |
| B95 | person | an empty file among others in the one-step mode | three objects, one of 0 bytes | browser |
| B96 | person | sizes on the edge of one PUT, and of a whole number of parts | whole, no empty part | browser |
| B97 | person | two drop zones on one page, the same file in both | two whole objects | browser |
| B98 | person | leaves after it is done | no question | browser |
| B99 | person | our server restarts just as the parts are to be joined | done, no part twice | browser |
| B100 | product | half an upload from 0.1.3, then this version | only the missing parts | browser |
| B101 | two tabs | two files are joined in the same instant, room for one | both done, over the total; the product's `check` refuses (README) | ✗ by design; seen once |
| B102 | person | the line dies without a word: no error, no offline | waits as long as the system does, then goes on | ✗ not run; pause and go on sends it again |

## Tokens and seals

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| S01 | attacker | changes any one character of a token | `bad_signature` or `malformed` | unit `test_every_changed_character_of_a_token_is_refused` |
| S02 | attacker | sends something that is no token (empty, not ASCII, 5000 long) | 401 `malformed` | unit `test_a_token_that_is_no_token_is_malformed` |
| S03 | person | uses their token for another person's key | 403 `bad_key` | unit `test_a_token_is_no_use_for_another_persons_key` |
| S04 | attacker | uses a token of another server | `bad_signature` | unit `test_another_servers_token_is_refused` |
| S05 | person | uses a token after it ran out | 401 `expired` | unit `test_expired_token_refused` |
| S06 | attacker | uses the size seal of one key for another | `bad_request` | unit `test_a_seal_is_no_use_for_another_key` |
| S07 | attacker | sends a seal that is none | 400, never 500 | unit `test_a_seal_that_is_none_is_a_bad_request` |
| S08 | attacker | claims another part size than was sealed | `bad_request` | unit `test_a_part_size_is_sealed_with_the_size` |

## Sizes, parts and cleaning up

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| S10 | person | asks for a file over the maximum | 413 `too_large` | unit `test_put_too_large` |
| S11 | person | goes over the batch's total | 413 `over_budget` | unit `test_put_over_budget_counts_stored` |
| S12 | attacker | declares less than they send, in parts | aborted in the bucket, `too_large` | http `test_complete_over_cap_aborts_in_bucket` |
| S13 | attacker | sends another ACL | another signature, refused | unit `test_another_acl_is_another_signature` |
| S14 | person | completes with a part missing | 409 `incomplete` | unit `test_complete_with_a_part_missing_is_incomplete` |
| S15 | person | completes again after a lost answer | `done`, with the key | unit `test_complete_again_after_a_lost_answer_says_done` |
| S16 | person | aborts | upload gone from the bucket | http `test_abort` |
| S17 | operator | sets the rules: orphans go after a day | CORS and lifecycle stored | http `test_ensure_rules` |
| S18 | old client | sends no part size and no seal at complete | as 0.1.2 | unit `test_without_a_part_size_nothing_changed` |
| S19 | attacker | sends deep JSON, a list, half a body | 400 `bad_request` | http `test_a_body_that_is_no_object_is_a_bad_request` |
| S20 | attacker | sends a huge body to the signer | 413 before it is read | http `test_a_huge_body_is_refused_before_it_is_read` |
| S21 | person | a name of dots, slashes, NUL or only spaces | a safe key | unit `test_odd_names_never_break_the_server` |
| S22 | worker | waits a real day for an orphan to go | gone | ✗ no real bucket here |

## The server reading back

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| S30 | worker | connection breaks in the middle of a file | `unreachable`, never a short file | http `test_a_stream_cut_short_is_never_a_whole_object` |
| S31 | worker | an answer is cut off, or no HTTP at all | `unreachable` | http `test_an_answer_cut_short_is_unreachable` |
| S32 | worker | bucket is down, or is not there | `unreachable`, `not_found` | http `test_unreachable`, `test_missing_bucket_is_not_found` |
| S33 | worker | goes on at an offset | the rest of the bytes | http `test_presigned_put_get_range_stream_delete` |
| S34 | worker | one request of a large zip member breaks, or meets a busy bucket | sent again, the member whole | unit `test_a_break_half_way_a_large_member_is_tried_again` |
| S35 | worker | the bucket stays away, or refuses | its reason, after four tries; a refusal at once | unit `test_a_break_that_lasts_and_a_refusal_are_raised` |
| S36 | person | an empty file as a zip, over a link | `not_a_zip` | http `test_an_empty_file_behind_a_link_is_not_a_zip` |

## Zips from strangers

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| S40 | attacker | a bomb in deflate, bzip2 or lzma | `too_large`, under 40 MB of memory | unit `test_a_bomb_costs_no_more_than_the_cap` |
| S41 | attacker | members that overlap | `unreadable` | unit `test_overlapping_members_are_unreadable` |
| S42 | attacker | a size that lies, low or high | never more than `max_bytes` | unit `test_a_size_below_the_real_one_is_unreadable` |
| S43 | attacker | zip64 sizes beyond the file | `unreadable` | unit `test_a_zip64_size_beyond_the_file` |
| S44 | person | a real zip64 | read | unit `test_zip64_is_read` |
| S45 | attacker | names with `../`, `/etc`, a drive letter | given as they stand, documented | unit `test_names_are_given_as_they_stand` |
| S46 | person | a zip cut off at any byte | `unreadable` or `not_a_zip` | unit `test_every_truncation_has_a_reason` |
| S47 | person | any one byte damaged | the data or a reason, no other exception | unit `test_every_damaged_byte_gives_the_data_or_a_reason` |
| S48 | attacker | a directory of many GB | `too_large` before it is fetched | unit `test_a_directory_over_the_cap_is_refused_before_it_is_fetched` |
| S54 | attacker | a directory of a million tiny entries | `too_large` before they are unpacked | unit `test_a_directory_of_too_many_entries_is_refused_before_it_is_unpacked` |
| S55 | person | a backup with 300,000 files in its filestore | opens | unit `test_a_big_filestore_fits` (sizes; opened once by hand, 190 MB) |
| S56 | attacker | an lzma member that claims a dictionary of 1 GB | only what the member can use | unit `test_an_lzma_dictionary_is_no_larger_than_the_member` |
| S57 | worker | reads a damaged member line by line | `unreadable` | unit `test_a_damaged_member_read_by_line_is_unreadable` |
| S49 | person | an encrypted member | `encrypted` | unit `test_an_encrypted_member_is_refused` |

## Links (`open_at_url`)

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| S50 | attacker | `file:`, `ftp:`, `data:`, a bare path | `refused`, nothing opened | unit `test_only_http_links` |
| S51 | attacker | a link that redirects inward | `bad_response`, not followed | http `test_a_link_that_redirects_is_not_followed` |
| S52 | attacker | a server that ignores Range and sends for ever | `bad_response`, not read to the end | http `test_a_server_that_ignores_range_is_not_read_to_the_end` |
| S53 | attacker | a link to a private address | ✗ not refused: the product judges the host (README) | ✗ by design |

## Not run here

| Id | Who | What | Expected | How |
|---|---|---|---|---|
| X01 | person | all of this against a real Hetzner bucket | the same | ✗ no bucket or key here; `scripts/spikes/object_storage_uploads/` |
| X02 | person | Firefox and Safari | the same | ✗ only Chromium on this machine |
| X03 | laptop | a lid really closed for an hour | as B24 and B25 | ✗ needs a laptop; the page is frozen and the URLs run out instead |
| X04 | person | NVDA, JAWS or VoiceOver reads it aloud | as B62 | ✗ only names, roles and live regions are checked |
| X05 | phone | the picker and background tabs of iOS and Android | done | ✗ needs a phone; 390 px and a frozen page only |
| X06 | person | 20 GB over a real line | done | ✗ too long; 3 GB is sent, 12 GB is started |
| X07 | worker | Python 3.10 | the same | ✗ only 3.12 on this machine; CI runs both |
| X08 | person | a copy that differs only outside the three MB looked at | taken for the same file | ✗ by design (README) |
