#!/usr/bin/env python3
import argparse,json,statistics
from pathlib import Path

def table(h,rows):return '| '+' | '.join(h)+' |\n| '+' | '.join(['---']*len(h))+' |\n'+'\n'.join('| '+' | '.join(map(str,r))+' |' for r in rows)
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);r=p.parse_args().root.resolve();e=r/'reports/rust_core/nui02d1_2';d=json.loads((e/'comparison.json').read_text());s=[]
 def add(name,body):s.append((name,body.strip()))
 def mb(n):return f'{n/1048576:.2f}'
 def kib(n):return f'{n/1024:.2f}'
 main_alloc=[next(x for x in d['exact_baseline'] if x['tag']=='alloc' and x['n']==100000 and x['unique']==100000)]+[next(x for x in d['allocation'] if x['mode']==m and x['n']==100000 and x['unique']==100000) for m in ['Interned','Arena']]
 add('Executive Summary',f'''**D1.2 — исследование компактного хранения, без production migration. Рекомендация: ARENA_COLUMNAR (dense AoS + shared byte arena), confidence MEDIUM.** Полная original BoundLocal identity восстанавливается из immutable records; SourceKey не является authority и bind вызывает настоящий LibraryReader с D1.1 root-FD validation и полным SHA-256.

На 100k distinct реальных files requested live Rust storage сокращено с {mb(main_alloc[0]['rust_live_delta'])} до {mb(main_alloc[2]['rust_live_delta'])} MiB ({d['requested_live_reduction_fraction']*100:.1f}%). Основной timing pass arena показал ~24,8 MiB ΔRSS, повторные диапазоны приведены ниже; cold media FD delta=0. B с Box strings использует больше allocations/physical heap, C удерживает compact spans/arena без individual string allocations.

Есть отрицательный результат: pure construction из уже resolved candidates у B/C **медленнее** простого Arc wrapping baseline. Исчезла большая часть retained memory, но interning/hash work не бесплатен; Library/SQLite resolution доминирует end-to-end. Stretch ≤15 MiB не достигнут и не получен удалением identity fields.

Проверены 1k/10k/100k/500k/1M logical occurrences, причём 500k/1M используют максимум 100k real unique sources; четыре дополнительных path/root distributions; full-source differential seals и все occurrence IDs/handles; actual mutation/R1/R2 binds, root swap и async retirement. 68 PCM + 8 remote + 5 Previous/Undo прошли на byte-exact hardened baseline. Compact native prepared path **NOT_QUALIFIED**. D2: READY_WITH_DECISIONS только для доказанных source-index invariants, без разрешения закрывать старые pinned leases.''')
 add('Initial Repository State','''HEAD `f7485adf555afee10539ead88284c1425353504c`; сохранён точный dirty baseline из **937** tracked/untracked nonignored files. HEAD/status/index/staged/unstaged diff, source hashes и baseline.tar.gz получены до создания исследовательского кода. Clean HEAD не использовался вместо текущих NUI/UX/D1.1 изменений.

Эксперимент расположен в `reports/rust_core/nui02d1_2/isolated`; код/команды — `tests/qualification/compact_source/`. Production authorizer, scanner/root hardening, QueueReducer, MAX_QUEUE=256, native protocol, Previous/Undo и remote policy не изменялись. Graphify list_workspaces снова вернул пустой список; audit выполнялся по актуальному source, не по вымышленному promoted graph.

В текущей mount-сессии старый D1 catalog сохранял dev52, тогда как реальные файлы имеют dev54. Original resolver правильно дал SourceChanged. Наследованный catalog и failure сохранены; создан **новый** trusted catalog через add_root + настоящий full scan тех же 100k файлов, с новым UUID/scope. Старые frozen identities не переписаны и не объявлены автоматически renewed. Btrfs FULL-per-file catalog build был остановлен как дорогая подготовка fixtures; partial DB и причина сохранены. Controlled builder продолжен на tmpfs, затем final DB перенесена SQLite backup на btrfs для всех сравниваемых readers.''')
 add('Existing ColdSourceRecord Layout','''A использует **неизменённый** D1 `ColdLocal`: size272, align16; candidate224, Stamp96, PathBuf24, Arc handle8; offsets candidate0, relative224, authority248, class256. Original file сохранён как byte-exact prefix isolated d1_research.rs; добавлен только child module исследования. Не заменены original fields/Clone/bind.

Primary A control воспроизводит original `Vec<Arc<ColdLocal>>` с естественным ростом capacity и occurrence `(128-bit ID, Arc)`24; никакого shrink и numeric-entry replacement в нём нет. Дополнительно сохранён NORMALIZED ARC CONTROL общего benchmark harness: те же ColdLocal objects, но scoped numeric entries и preallocated Vec. Он не выдаётся за точный original baseline; все его raw результаты оставлены.

`layout.jsonl`, `cardinality-*.jsonl`, allocator reports и exact-baseline code позволяют отделить object layout, wrappers и supporting allocations. `size_of=272` не считается полным footprint.''')
 add('Memory Attribution',table(['Поле / allocation','Bytes','Sharing / constraint'],[
 ['item + representation + selected revision','24','ID values exact; revision can share context'],
 ['canonical + selected + encoded digest','16+32+32','All literal bytes retained; no digest-only source merging'],
 ['Stamp','96','7×64-bit fields + Option<u128>32 + alignment; lossless compact payload72 + presence flag'],
 ['candidate absolute PathBuf + relative PathBuf','24+24 inline + buffers','Root/prefix duplicated in original; exact raw bytes must restore'],
 ['authority Arc handle','8','Shared immutable factory/root scope; mutable revocation observed by reference'],
 ['ColdLocal class + outer padding','1+15','BoundLocal domain encoded in typed compact constructor/header'],
 ['Arc allocation header','16 (two usize)','Per unique original object; requested allocation includes header'],
 ['original source Vec','8×capacity','100k grows to capacity131072; exact baseline retains it'],
 ['occurrence','24','Original128bit ID preserved; actual queue/provenance tables excluded']])+'''

glibc counting build records requested live/peak/total Rust bytes, calls and actual malloc_usable_size totals; mallinfo2 captures allocator state including non-Rust allocations. Usable−requested describes slack, не полный per-chunk metadata overhead: allocator headers/fragmentation нельзя точно приписать отдельному record по RSS. Rust counters exclude SQLite/codec C allocator and include observer/JSON overhead; RSS/PSS include process/shared pages. Timing executable has no counting allocator.

Compact Row184 stores item/rep16 + canonical/selected/digest80 + seven64-bit Stamp fields56 + birth12816 + context/dir/base/flags16. No packed unsafe accesses, no row padding to justify a full SoA rewrite. Authority/revision Context16, string Span8, opaque public SourceKey16. SourceKey is wider than internal source slot32; namespace is shared once by batch, so occurrence remains24.''')
 cards=[]
 for name,x in sorted(d['cardinality'].items()):cards.append([name.replace('cardinality-',''),x['sources'],x['roots'],x['directory_prefixes'],x['basenames'],x['digests'],x['relative_path_min'],x['relative_path_max']])
 add('Corpus Cardinality Analysis',table(['Profile','Sources','Roots','Dir prefixes','Basenames','Digests','Min relative B','Max relative B'],cards)+'''

Основные 100k — настоящие independent files D1: unique inode, representation и encoded digest (fixed-length title differs), same PCM seed intentionally. Catalog rebuilt via real scanner; источник не имитирован одним Path. Corpus manifest содержит recipes/source references, exact bytes/hashes для дополнительных profiles и source manifest D1.

Дополнительно: 16 roots с повторяемыми basenames, deep shared Unicode hierarchy, long unique parent directories, реальные non-UTF8/backslash/slash-like Unix names. Все layouts получают одинаковые sources и fixed seed23456789. Directory pool делит **полный** directory prefix, не реализует trie всех общих внутренних компонентов: уникальные длинные parents по-прежнему занимают память. Это измеренный предел выбранной простой схемы.''')
 add('Existing Identity/Security Contract','''Frozen selection включает original item/rep/revision, canonical16/selected32/digest32, полный Stamp, raw absolute/relative path semantics и original opaque Arc authority (library UUID, factory canonical DB scope, root ID/path/anchor). Renewal policy хранится immutable на snapshot; смешанные policies требуют разных tables/namespaces. При read текущая mutable Library row не запрашивается.

Record/SourceKey не является разрешением открыть файл. Bind reconstructs old ColdLocal и вызывает его unchanged bind → actual LibraryReader.authorize → preserved open_authorized_beneath → opened-root-FD anchor → component traversal → media Stamp → full SHA/pin → revision/cancel checks → full original identity/context checks.

BoundLocal-only constructor явно отвергает LegacyLocal/Remote. Отсутствие/ошибка key не создаёт path fallback. Это scoped metadata representation, не фиктивная universal source abstraction. Remote interning не реализован; existing request/entity/credential equality остаётся отдельным действующим contract.''')
 add('Candidate A — Baseline','''Primary A — точный object/occurrence shape D1: per-source Arc<ColdLocal>, full PathBuf buffers, original Arc-per-occurrence strong references, growing source Vec. Source selection производится тем же настоящим d1_select; дополнительный multi-root pooling lookup одинаков для всех layout comparisons. Reader/SQLite connections освобождаются после selection во всех кандидатов, чтобы сравнивать source storage отдельно от mutable query owners.

Object construction и occurrence Arc cloning измерены отдельно от real SQL/materialization. Direct Arc lookup не требует нового SourceKey; namespace safety относится к B/C. Generic NORMALIZED ARC CONTROL оставлен как дополнительная проверка shared adapter, но primary A numbers берутся из exact-baseline-* artifacts. Так контейнерная capacity и atomic clone cost не исчезают из контроля ради удобного результата.''')
 add('Candidate B — Interned Table','''Dense Vec<Row184>, shared context table и byte-string interner с Vec<Box<[u8]>>. Root/factory/revision не дублируются per source. Directory prefixes и basenames сравниваются по всем Unix bytes. Full source equality применяется после hash collision, а не выводится из hash alone.

Build-only heads/next dictionaries и context cache освобождаются при immutable publication. Стабильный row index не переиспользуется внутри generation. B значительно уменьшает retained storage относительно A, но каждый unique byte string имеет отдельную heap allocation/fat pointer; allocator fragmentation заметна в RSS и циклах rebuild.''')
 add('Candidate C — Arena/Columnar','''Та же dense AoS identity Row184 и тот же interning/equality algorithm; byte strings хранятся в одном Vec<u8> со Span(offset32,length32). String dictionary содержит compact spans вместо fat Box pointers; individual path-string allocations отсутствуют. Нет bit compression, varint, mmap pager, unsafe row packing или universal storage framework.

Bounds проверяются при каждом append; arena≤u32::MAX bytes и reserved slot sentinel ограничивают capacity без wrap. Raw strings reconstruct через OsString::from_vec, не UTF-8 conversion. Поскольку Row184 уже без padding и bind/reconstruct требуют все поля, многоколонная SoA добавила бы API/GC complexity без доказанной memory выгоды. Рекомендация ARENA_COLUMNAR обозначает именно arena+dense AoS, не неисполненный SoA benchmark.''')
 add('Candidate D — Frozen Snapshot','''D опционален и не реализован как четвёртый storage engine. Обычный item/rep ID к mutable catalog row отвергнут: unchanged logical item после rescan может указывать на другую representation/Stamp/digest. Mutation traces показывают R2 identity rejection и неизменность original index; подстановка current row скрыла бы смену source.

Безопасный database-backed D потребовал бы immutable/versioned identity snapshot, version ID, transactional export, trusted authority lifetime отдельно от disk bytes, crash/recovery, GC и measured lookup I/O/storage growth. RAM-only keys могли бы уменьшить literal payload, но такого результата без реального snapshot lifecycle не заявлено. Новый production schema/pager ради PoC не добавлен.''')
 add('SourceKey Design','''Opaque SourceKey{owner:u64,index:u32} size16. Owner — checked monotonic process-local table ID, не cryptographic authority и не queue revision. Внутри immutable table indices стабильны; slot reuse отсутствует. Row removal/rebuild создаёт другой owner; old key against current table даёт WrongTable, out-of-range даёт InvalidKey. u32::MAX зарезервирован для chain sentinel; checked generation/slot/span overflow tests не выделяют гигабайты.

Batch содержит Arc snapshot и internal occurrence slots под **закрытыми fields**; доступны readonly getters. Ранний прототип позволял заменить snapshot без slots и тем самым нарушить pairing. Этот неудобный результат сохранён: внешний safe-Rust reproducer компилировался до fix и получает E0616 после. Copy числового slot из другого namespace не является public source-handle API.

Old snapshot metadata можно читать под удерживаемым Arc; она остаётся original identity. Его bind после retire запрещён. Persisted/cross-process keys не поддерживаются; process restart требует нового table/handle context, а не восстановления authority по integer.''')
 add('Immutable Ownership Model','''Builder единолично владеет mutable rows/intern dictionaries; finish публикует Arc<Snapshot> с private immutable data. Snapshot owns rows/paths/contexts; contexts держат original authority references, но не media FD. Outstanding reads/tasks держат Arc и не допускают use-after-eviction. После последнего Arc вся generation освобождается; ключ сам memory не удерживает.

Retirement — metadata lifecycle, не revocation library authority и не native playback state. Existing warm Undo хранит exact SessionSource/pin, history принадлежит QueueReducer; они не мигрированы. Future cold Undo, удерживающий целую100k generation ради одного record, удерживал бы десятки MiB: это не укладывается автоматически в existing8 records/64KiB. Нужен отдельный bounded extraction/shared-record policy и charge в D2, без второго Undo owner.

Prototype batch occurrences используются для measurement/reference mapping, не становятся authoritative playback order. MAX_QUEUE и current provenance/strict-fence semantics сохранены.''')
 add('Identity Equality/Collision Rules','''Accepted BoundLocal identity equality = exact item/rep + selected revision/context + original opaque authority identity + canonical16/selected32/digest32 + all Stamp bits (including birth presence) + exact raw relative/derived absolute bytes + snapshot policy/domain. Context equality conservatively requires the original Arc authority; identical-looking independently revocable authorities не объединяются.

Hashes ускоряют поиск; heads+next collision chains сравнивают полные Row/byte values. Forced-zero hashes проверены на different item/same bytes, rep, canonical, selected, digest, revision, Stamp extremes, None/Some0/max birth, library UUID, root scope и path spellings. Duplicates получают один B/C source row, но different128bit occurrence IDs.

Два реальных одинаково encoded файла в одной Library имеют разные items/representations/canonical/selected и не сливаются. Две реальные Library UUIDs, зарегистрировавшие тот же root/file, также не сливаются. Remote/Legacy construction отвергается типизированно, а не получает fictitious BoundLocal identity по URL/path. Worst-case adversarial collision build time может стать quadratic; correctness проверена, performance под злонамеренными collisions не квалифицирована.''')
 add('Path and Root Interning','''Root bytes/anchor/factory scope хранятся в shared original Authority. Absolute path не дублируется: builder сначала доказывает byte-exact root+relative derivation; reconstruction использует frozen root, не current DB/root discovery.

Relative bytes делятся по **последнему slash byte**, сохраняя exact prefix (включая duplicate separators) и basename. Нет lossy conversion; реальные non-UTF8, Unicode, backslash и Unicode slash-like bytes проверены. Empty/absolute/parent-relative/too-deep paths отвергнуты. Long prefixes/shared directories и long unique parents измерены отдельно.

После подтверждения функциональности локально удалены temporary component Vec и временный root.join buffer из byte validation. Before/after source и counters сохранены: на100k pre-resolved arena устранены300000 allocation calls, retained data не изменились. Это local implementation simplification, не удаление root/media security checks. Production код не трогался.''')
 mem=[]
 for name,x in zip(['A exact D1','B interned','C arena'],main_alloc):mem.append([name,mb(x['rust_live_delta']),mb(x['rust_peak_over_baseline']),x['rust_allocation_calls'],kib(x['rss_delta_kib']),x.get('table',{}).get('sources',100000)])
 add('Memory/Allocation Benchmarks',table(['100k distinct','ΔRust live MiB','Rust peak MiB over base','Calls incl selection/verification','ΔRSS MiB counting build','Unique'],mem)+'''

Полная matrix:45 timing cells +45 allocator cells, primary exact A ещё15+15 cells, all five sizes. Same K1; Mixed K=min(N/10,100k); Distinct K=N до100k, дальше **distinct_capped K100k**, не миллион independent sources. Все logical IDs128bit; supporting order/history/provenance/native maps не объявлены бесплатными и не включены в source-only target.

Counting-build RSS не смешивается с primary timing RSS: instrumentation меняет heap layout/code pages. Primary timing/repeated ranges показаны отдельно. Requested live, malloc usable, glibc allocated/free arenas и RSS/PSS не взаимозаменяемы. Clear/drop закрывает все source references, но allocator может оставить физические страницы; это не объявлено reachable leak.''')
 rpt=[['A exact',d['exact_baseline_repeated']['rss_mib'],d['exact_baseline_repeated']['end_to_end_ms']]]+[[m,d['repeated_main'][k]['rss_delta_mib'],d['repeated_main'][k]['end_to_end_ms']] for k,m in [('b','B interned'),('c','C arena')]]
 rows=[[n,x['n'],f"{x['p50']:.2f}",f"{x['min']:.2f}–{x['max']:.2f}",f"{y['p50']:.1f}"] for n,x,y in rpt]
 latency=[]
 exact=d['exact_baseline_resolved']
 primary=next(x for x in d['exact_baseline'] if x['tag']=='timing' and x['n']==100000 and x['unique']==100000)
 latency.append(['A exact',f"{(exact['pre_resolved_source_construct_ns']+exact['entries_ns'])/1e6:.2f}",'—','—',f"{exact['entries_ns']/1e6:.2f}",f"{primary['lookup_ns']['p50']}/{primary['lookup_ns']['p95']}",f"{primary['reconstruct_ns']['p50']}/{primary['reconstruct_ns']['p95']}"])
 for mode,label in [('Interned','B interned'),('Arena','C arena')]:
    resolved=next(x for x in d['pre_resolved'] if x['mode']==mode);phase=resolved['phase_ms'];sample=next(x for x in d['timing'] if x['mode']==mode and x['n']==100000 and x['unique']==100000)
    latency.append([label,f"{resolved['pre_resolved_build_ms']:.2f}",f"{phase['path_intern_ns']:.2f}",f"{phase['dedup_ns']:.2f}",f"{phase['entries_ns']:.2f}",f"{sample['lookup_ns']['p50']}/{sample['lookup_ns']['p95']}",f"{sample['reconstruct_ns']['p50']}/{sample['reconstruct_ns']['p95']}"])
 add('Build/Lookup Latency',table(['100k distinct','Fresh-process N','ΔRSS median MiB','RSS min–max MiB','End-to-end median ms'],rows)+'\n\n'+table(['100k pre-resolved, single process','Build incl entries ms','Intern ms','Dedup ms','Entries ms','Hot lookup p50/p95 ns','Reconstruct p50/p95 ns'],latency)+'''

Build columns используют отдельный pre-resolved run; hot lookup/reconstruction columns — primary stream run. Exact A build включает original Arc object construction и occurrence Arc clones; B/C включают весь pre-resolved builder route, включая его bookkeeping. Breakdown не обязан суммироваться в wall time: loop/observer/drop overhead записан отдельно в raw samples. Малые значения lookup зависят от clock granularity и integer division на64; они не доказывают преимущество одного layout на1ns. A reconstruction sample включает clone + equality, B/C reconstruction sample — materialization; это наблюдаемые операции разных APIs, не одинаковый instruction benchmark.

Construction samples N=4, поэтому build p95/p99 не выдуманы. Отдельно сохранены real resolve SQL, candidate materialization, UUID/context/factory/revision work (включая одинаковый extra root-ID lookup), source construction, interning, dedup, publication и occurrence references. Input full-identity sealing — observer overhead с отдельным временем. Full-source/entry verification проходит после construction и измеряется отдельно.

Pure pre-resolved comparison честно показывает недостаток B/C: interning/dedup обходятся дороже простого Arc allocation в A. End-to-end нельзя назвать allocation benchmark: Library/SQLite и filesystem metadata составляют основную часть. Streaming route избегает тяжёлого временного Vec<ColdLocal>; pre-resolved route отдельно показывает transient footprint и allocator retention.

Lookup1000 samples uses64 repeated hot-key operations per timing sample (clock amortization); reconstruction/identity verification1000 samples separately. Это hot lookup, не universal cold-cache SLA. Actual bind и полного SHA latency не включены в metadata lookup. p99 не заявлен; CPU не эксклюзивен.''')
 add('Fragmentation/Rebuild','''8 циклов на layout: create100k → remove20k → re-add those20k real frozen identities → shuffle references → new namespace → release old generation. Число unique identities остаётся100k; это churn/compaction, а не100k новых независимых файлов на каждом цикле. Fixed pre-resolved input pool явно удерживается и измеряется отдельно.

Two-generation peak, after-release requested live и RSS записаны в rebuild-*.jsonl; Weak previous generation после release исчезает. Rebuild compacts whole immutable table; tombstone/slab reuse не вводится. Reachable heap не накапливается безгранично; RSS/glibc retained arenas могут оставаться высокими после drop. Цена whole-generation retention и временного double storage существенна для future Undo/history/pending tasks и не скрыта преимуществом compact record.''')
 auth=[]
 for sample in map(json.loads,(e/'authorization-latency.jsonl').read_text().splitlines()):
    measurements=sample['samples'];assert sample['status']=='PASS' and len(measurements)==100 and all(x['hash_bytes']==574 and x['fd_after_drop_delta']==0 for x in measurements)
    def pct(field):
        values=sorted(x[field] for x in measurements);return f'{statistics.median(values)/1000:.2f}/{values[94]/1000:.2f}'
    auth.append([sample['mode'],sample['policy'],len(measurements),pct('bind_ns'),pct('hash_wall_ns'),pct('hash_cpu_ns')])
 add('Real Authorization Integration',table(['Actual unchanged bind','Policy','N','Bind p50/p95 μs','Full SHA wall p50/p95 μs','Full SHA CPU p50/p95 μs'],auth)+'''

Отдельный authorization-latency runner измеряет полный synchronous bind до возврата lease, затем drop и проверку FD. Это100 реальных574-byte sources/layout/policy, fixed layout order, warm filesystem/SQLite; baseline вызывает original ColdLocal.bind напрямую. Root открывается и проверяется заново, full574-byte SHA выполняется на каждом bind. Такие маленькие files и порядок замеров не позволяют заявить скорость hashing больших tracks или причинное ускорение compact adapter. Raw600 samples, binary/source hashes и команда сохранены; native preparation сюда не входит.

B/C adapters выполняют SourceKey validation → original frozen ColdLocal reconstruction → existing scope check → настоящую hardened LibraryReader authorization → original identity/context equality → PinnedLocalFile lease. Storage does not authorize itself. Invalid/wrong table/retired keys отвергаются; index never opens AutomaticLocal.

19 mutation scenarios ×2 policies ×baseline/B/C: unchanged, bytes, size, same-byte rewrite/ctime, mtime, identical-byte new inode, atomic replacement, final/intermediate/root symlinks, root rename/replacement, metadata revision, unchanged/different-rep rescan, unavailable/revoked scope, hash cancellation и deterministic root swap. Raw errors/results B/C совпали с original C policy; failed binds не меняют frozen records.

R1 требует original selected revision. R2 выполняет actual current-revision authorization и принимает только исходную identity/root context; metadata-only revisions допустимы, changed representation отвергается. R2 не выбран для production. Root-swap после pathname check дал SourceChanged и0 hash bytes во всех B/C cases, подтверждая D1.1 opened-FD gate. Unchanged actual two-source identical-bytes fixture bind сохраняет full128bit occurrence ID и выполняет полный574-byte SHA каждый раз. Lease drop возвращает FD count.''')
 add('Concurrency/Snapshot Safety','''Детерминированные worker/channel tests B/C: retirement во время actual authorization; catalog revision+file replacement; cancellation на hash read. Пока worker удерживает Arc, old metadata доступна и неизменна. Current generation отвергает old SourceKey. Поздний completed grant после retirement отвергается adapter post-check, pin drop освобождает FD; после worker exit old Weak исчезает.

Это isolated source-index acceptance guard, не новая native owner/Grant qualification. Между возвращением bind result и будущим playback commit owner всё равно обязан атомарно проверить current intent/queue revision/generation/epoch и source-table namespace. Table retirement не равна revocation library permission; ранее реконструированный candidate не становится новым grant без fresh authorizer. Slint UI в этих security decisions не участвует.''')
 add('Security Regression','''Current library suite24/24 прошёл; отдельно повторены18 D1.1 root cases на btrfs и tmpfs с current isolated source. Original production hardening body сохранён, test hooks/counters существуют только в isolated artifacts. Existing source identity negative matrix, full digest, cancellation/revision и source class boundaries проверены.

Наследованный catalog dev52→actual dev54 не «исправлен» переписыванием frozen fields: его отказ сохранён, benchmark использует новый explicit registration scope. Same-content/different identity не merged. Invalid/foreign generation и forced collisions не принимают другой source. Constructor Boundary остаётся BoundLocal-only, без неявной Legacy/Remote projection. SourceKey integer — locator, не secret access token.''')
 add('Native Baseline Results','''Повторно исполнены **68/68** existing native cases: different_frames=0, overflow=false;8/8 bounded remote cases;5/5 Previous/Undo probes. Использован byte-exact D1.1 hardened runtime/previous artifact после проверки его source manifest против текущего tree; это честный повторный запуск unchanged baseline, не новая compilation compact pipeline. Raw commands/hash/source proof сохранены.

Native runner status PARTIAL_DEVELOPMENT_RUN/production_certificate=false не переименован. Remote request/entity/refresh policies и exact warm Undo/Previous остались прежними. Компактный source index не установлен в ApplicationOwner, не квалифицирован на prepared BoundLocal handoff и не проходит вместо этого через LegacyLocal. **D1_2_NATIVE=BASELINE_PASS; compact native pipeline NOT_QUALIFIED.**''')
 add('Rejected Designs','''Rejected: mutable catalog-row reference вместо frozen data; digest-only dedup; dropping canonical/selected/Stamp bits ради target; lossy UTF8; raw u32 handle вне namespace; reused slots без generation; publicly replaceable batch snapshot; implicit Legacy fallback; treating index as authority; pin/cache eviction из самого compactness; retaining arbitrary whole generations under unmodified Undo budget; new production SQLite schema/credential store/state machine.

No SoA/bit compression/paging framework introduced solely to approach15MiB. The184B literal row already17.55MiB at100k, plus2.29MiB occurrences before paths. Deriving IDs or compressing correlated metadata would require extra proof/versioning/fallback and different benchmarks. Current original bytes remain explicit.''')
 add('Winner & Runner-Up',f'''**Winner: C, shared byte arena + dense immutable AoS. Runner-up: B, interned Box-string table.** A remains the exact D1 control and has the cheapest simple wrapping path, но существенно больший retained footprint.

C сохраняет те же184B rows/equality algorithm, но убирает десятки тысяч individual string allocations и allocator fragmentation. Это небольшой Span/Vec implementation, не сложная compression subsystem ради1–2MiB. Повторные RSS ranges и allocation counts позволяют оценить выгоду, не только одну удачную выборку. Exact A→C requested-live reduction {d['requested_live_reduction_fraction']*100:.1f}%.

Ориентир ≤25MiB ΔRSS приблизительно достигнут в основных arena timing samples; ranges сохранены, это не security gate. ≤15MiB и faster pure pre-resolved construction **NOT_MET**. На long-unique paths преимущество меньше и path bytes остаются значимыми. Рекомендация не утверждает optimality для всех filesystem/library distributions.''')
 add('Migration Feasibility',table(['Area','Future change / invariant','Risk / allocation boundary'],[
 ['LibraryReader','Bulk frozen extraction scoped to trusted reader/revision, no change to actual full bind','Avoid repeated DTO/path allocation only with proof; no current mutable-row alias'],
 ['Candidate types','Keep exact original fields; explicit context/policy namespace','Byte/revision/canonical compatibility; materialize full DTO only at boundary'],
 ['ApplicationOwner maps','Immutable class/source table separate from optional leases','Missing key/lease typed failure; no bound_local→Legacy fallback'],
 ['SessionSource','Separate frozen metadata reference from existing exact warm source','No new admission route; retained authority must remain real'],
 ['QueueEdits / Undo','Exact warm sources unchanged; bounded cold record extraction if chosen','Whole-generation Arc can exceed64KiB intent; maintain8 records/strict fence'],
 ['Queue snapshots / Slint','Project only needed data, no security decisions in UI','Avoid rebuilding full DTO/path per visible row'],
 ['History / pending work','Explicit old generation lifetime and cancellation/acceptance guards','Peak2+ generations and genuine owner intent checks'],
 ['Thin Vec','Scoped source slot32 under table namespace, ID128/provenance unchanged','No cap increase/migration here; source index not order owner']])+'''

Source index отвечает за storage и immutable identity, не за момент освобождения pinned FD. Product decisions A–F из D1 (permission time, object/content/current representation, renewal, Previous, cold Undo, per-class policy) не приняты за владельца. NUI-02D2 должен сохранить real native guards и отдельно квалифицировать bounded leases/prepared paths.''')
 add('Unqualified Scenarios','''Полный перечень — unqualified.json. Главные: compact native owner/prepared path; cold Previous/Undo semantics; Remote/Legacy compact storage; durable/cross-process keys and snapshot recovery;1M independent sources (тестировалось до100k unique);4GiB arena/very many roots at scale; hostile FS/inode-reuse universal guarantees; adversarial hash-collision construction performance.

Missing targets не скрыты: pure construction speed и15MiB stretch не достигнуты. Existing D1 identity/availability limits сохраняются. Замер hot-key lookup не заменяет холодный random working-set/реальную native preparation. Fixed seed/corpus поддаются повторению, но confidence MEDIUM из-за одного Linux host и ограниченного числа full-build repetitions.''')
 add('Git Preservation','''initial-hashes.json и baseline.tar.gz фиксируют все937 source files до эксперимента. preservation.json подтверждает их побайтную неизменность, HEAD/index/staged/unstaged diff и старые dirty NUI/UX changes. Production source/queue/native/MAX_QUEUE не менялись.

Research-only patch и new-files-only patch проверены реальным применением **вне live Git worktree**, затем output bytes сравниваются с final source. Это избегает silent patch skip при git apply из вложенного repository directory. Source/binary hashes, exact old Cold prefix, actual compiler versions, original/final source snapshots, raw samples/failed experiments сохранены. Никаких staging/commit/reset/clean/rebase.''')
 add('Reproduction Commands',r'''Cwd `<repo>`; use NEW_EVIDENCE с копией initial-hashes.json и извлечённым baseline.tar.gz в `NEW_EVIDENCE/isolated`. Не запускайте prepare поверх уже patched copy. Нужен symlink isolated/tests/artifacts на существующие owned inspector fixtures, как записано в environment/source proof.

```bash
python3 tests/qualification/compact_source/prepare.py --evidence NEW_EVIDENCE
cargo build --release --offline -j 1 --manifest-path NEW_EVIDENCE/isolated/native/Cargo.toml -p liteplayer-library --example d12_index --target-dir NEW_EVIDENCE/target
# Copy target/release/examples/d12_index to NEW_EVIDENCE/index-timing.
cargo build --release --locked --offline -j 1 --manifest-path NEW_EVIDENCE/isolated/native/Cargo.toml -p liteplayer-library --example d12_index --features d12-countalloc --target-dir NEW_EVIDENCE/target
# Copy executable to index-alloc; keep the timing artifact separate.
python3 tests/qualification/compact_source/corpus.py --evidence NEW_EVIDENCE
python3 tests/qualification/compact_source/run.py --evidence NEW_EVIDENCE --binary NEW_EVIDENCE/index-timing --phase scan
python3 tests/qualification/compact_source/run.py --evidence NEW_EVIDENCE --binary NEW_EVIDENCE/index-timing --phase smoke
python3 tests/qualification/compact_source/run.py --evidence NEW_EVIDENCE --binary NEW_EVIDENCE/index-timing --phase timing
python3 tests/qualification/compact_source/run.py --evidence NEW_EVIDENCE --binary NEW_EVIDENCE/index-alloc --phase allocation
python3 tests/qualification/compact_source/run.py --evidence NEW_EVIDENCE --binary NEW_EVIDENCE/index-timing --phase profiles
python3 tests/qualification/compact_source/run.py --evidence NEW_EVIDENCE --binary NEW_EVIDENCE/index-alloc --phase rebuild
cargo test --locked --offline -j 1 --manifest-path NEW_EVIDENCE/isolated/native/Cargo.toml -p liteplayer-library --lib --target-dir NEW_EVIDENCE/target-unit
```

 Primary exact A additionally builds `--example d12_exact_baseline` (normal/count feature), runs its binaries as `DB N UNIQUE stream SEED`; use all same N/K cells, repeats, and resolved route. Additional actual equal-byte representation test builds `--example d12_equal_bytes` and takes `FIXTURE OUTDIR`. Actual authorization latency builds `--example d12_authorization_latency` without counting feature and runs with `NEW_EVIDENCE/corpus/library.db`; save stdout as authorization-latency.jsonl. Namespace compile-fail reproducer is archived outside examples; expected failure E0616 is part of key-safety evidence.

Timing binaries precede allocator feature builds and are copied before replacement. All representations are one current isolated package, avoiding cross-root Cargo source-cache reuse; source hashes and argv explicit. Source-kind/metadata/native qualification are separate.

Native baseline: verify current source against native-baseline-source-proof.json, then rerun existing run_headless_authority.py, run_remote_session.py with the8 saved cases and run_queue_architecture_previous.py using exact hardened binaries. These commands/fixture references remain in logs and execution JSON. summarize.py expects copied raw baseline directories, all repeats/exact controls; report.py renders this document. Runtime/D1 fixtures and versions are local documented dependencies, not portable cross-platform certification.''')
 add('Final Status','''```text
D1_2_MEMORY_ATTRIBUTION:          PASS
D1_2_FROZEN_IDENTITY:             PASS
D1_2_SOURCEKEY_SAFETY:            PASS
D1_2_SECURITY:                    PASS (tested BoundLocal scope)
D1_2_SCALE:                       PASS
D1_2_AUTHORIZATION_INTEGRATION:    PASS (isolated B/C adapters)
D1_2_NATIVE:                      BASELINE_PASS
D1_2_PRESERVATION:                PASS
D1_2_OVERALL:                    PASS
RECOMMENDATION:                  ARENA_COLUMNAR
CONFIDENCE:                      MEDIUM
NUI_02D2_READINESS:              READY_WITH_DECISIONS
```

PASS означает успешное исследование представления frozen source identities. Compact native prepared/owner path остаётся NOT_QUALIFIED. Решения D1 A–F и source-lifetime/Undo/history budgets не заменены выбором layout; production migration, cold lease policy и изменение очереди не выполнены.''')
 assert len(s)==28
 (r/'docs/architecture/nui-02d1-2-compact-frozen-source-index.md').write_text('# LitePlayer — NUI-02D1.2: Compact Frozen Source Index\n\nResearch + isolated proof of concept. Evidence: [`reports/rust_core/nui02d1_2/`](../../reports/rust_core/nui02d1_2/).\n\n'+'\n\n'.join(f'## {i}. {name}\n\n{body}' for i,(name,body) in enumerate(s,1))+'\n')
if __name__=='__main__':main()
