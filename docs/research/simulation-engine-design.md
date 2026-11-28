# Simulation Engine и Engine Integration — проект по актуальной схеме

Статус: архитектурное предложение для согласования; RPC и Engine Client не реализованы. Автономное дневное ядро v1 находится в [`services/simulation-engine`](../../services/simulation-engine/README.md). Основа: `docs/scheme.drawio`, страницы Services & Ownership и Flow & Components, и `strict-simulation-interpreter.md`. Имена полей ниже концептуальны: это не готовая .proto-схема.

Уточнение после согласования модулей: поддержка YAML, независимых вкладов, дневного шага и выбираемого агентом rolling/expanding/повторного обучения принята в `strict-simulation-interpreter.md`. Предложение ниже об исключительно внешней однократной калибровке не является утверждённым ограничением: Engine потребуются доверенные fit/predict операции для явно заданных режимов переобучения. Согласован фиксированный информационный cutoff на начало симуляции: реальные наблюдения после начала запрещены; переобучение использует только допустимую исходную историю и/или уже рассчитанные данные текущей симуляции. Cutoff не движется с моделируемым днём. Ветки исключены из текущего scope: один запуск — одна траектория. Версия входных данных фиксируется immutable snapshot до запуска; поздние исправления не применяются. Ранние предложения о сравнении веток не являются требованиями текущей версии.

## 1. Границы из схемы

- Simulation Engine — отдельный сервис `services/simulation-engine`, gRPC CompilePlan / ExecutePlan, без своей БД и без обращений к Registry/Market Data.
- Engine Integration — внутренний компонент Simulation Service, не третий сервис. Engine Client вызывает Engine и переводит ответы в локальные доменные объекты.
- Run Coordinator получает Document, загружает точные версии модулей из Module Registry и управляет workflow.
- Data Preparation заполняет требования плана через Market Data и формирует фиксированный Data Snapshot.
- Portfolio Risk получает готовые траектории; расчёт risk report и выдача RunResult не входят в Engine.
- В актуальной схеме есть Run Results DB под владением Simulation Service. Это её ответственность, а не хранилище Engine. Предыдущие предложения без истории не переопределяют эту схему.

> 🧠 **From Hindsight memory (Simulator core v2 and unified data interface)** — ранее зафиксирована целевая последовательность compile-before-prepare и исполнение фиксированного плана на snapshot без повторного разрешения версий. Текущая схема сохраняет её и явно выделяет Engine в отдельный gRPC-сервис.

## 2. Контур вызовов

```text
Run Coordinator
  ├─ Scenario Agent → Document
  ├─ Module Registry → exact ModuleBundle + admission decisions
  ├─ Engine Client.compile(CompileInput)
  │    └─ Engine.CompilePlan → CompiledPlan + DataRequirements
  ├─ Data Preparation.prepare(requirements, portfolio, cutoff)
  │    └─ PreparedSnapshot + calibration artifacts + initial history
  ├─ Engine Client.execute(plan, snapshot)
  │    └─ Engine.ExecutePlan
  │         ├─ bind + validate
  │         └─ isolated offline runner → ExecutionResult
  ├─ Portfolio Risk.assess(ExecutionResult)
  └─ Result Delivery / Run Results DB
```

Coordinator управляет последовательностью. Client не вызывает Data Preparation, Registry, агентов или Portfolio Risk самостоятельно. Стрелка Engine Client → Data Preparation на схеме означает передачу требований через workflow, не скрытую оркестрацию внутри транспортного клиента.

Внутренний bind — часть ExecutePlan, не обязательный третий RPC. Он повторно не загружает данные: проверяет уже переданный snapshot и создаёт готовый execution bundle.

## 3. Simulation Engine: внутренние компоненты

| Компонент | Ответственность |
|---|---|
| gRPC Adapter | Wire schemas, входные лимиты, deadlines/cancellation, перевод статусов |
| Contract Validator | ModuleSpec/ScenarioSpec/FieldSpec, версии языка, операция/порт/параметр |
| Plan Compiler | Проверка admission context, разрешение портов, типы/единицы/оси, current-step DAG, lagged state, поддерживаемость |
| Requirement Builder | Вывод data/calibration/initial-history/calendar requirements из разрешённого графа |
| Artifact Codec | Каноническая сериализация, digests и проверка целостности переносимого плана |
| Snapshot Binder | Соответствие snapshot требованиям, PIT/revisions, coverage/freshness, calibration provenance, начальные состояния |
| Execution Supervisor | Process isolation, квоты, timeout, cancellation и ограничение результата |
| Offline Interpreter | Выполнение AST, доверенных primitives, state transitions, RNG и runtime invariants |
| Result Builder | Типизированные траектории, lineage, checks, warnings и execution manifest |

Нет Registry client, HTTP data adapters, LLM, DB repository, портфельного risk-report builder. Primitive registry встроен и версионирован; это доверенный код Engine, не разрешение загружать произвольный Python из ModuleBundle.

### Важное уточнение изоляции

gRPC-процесс неизбежно использует сеть для обслуживания RPC. «Без сети» относится к вычислительному worker: у него нет исходящего сетевого доступа, секретов, клиентов внешних сервисов или доступа к чужой файловой системе. Worker получает bounded bundle через локальный IPC. API-процесс также не выполняет внешние data/registry запросы.

В MVP нужен ограниченный worker pool или строгий semaphore, а не бесконтрольный subprocess на каждый запрос. У cancellation должен быть путь до остановки worker; завершение RPC само по себе не останавливает вычисление.

## 4. Engine Integration / Engine Client

Место размещения Engine Client пока не определено: прежний Python MVP удалён, а отдельный сервис-оркестратор ещё не реализован.

```text
port.py          EngineClient interface и локальные типы вызовов
client.py        GrpcEngineClient: channel, deadlines, request/response handling
mapping.py       domain ↔ proto; не экономические преобразования
errors.py        typed transport/protocol failures
```

Публичный порт:

```python
compile(input: CompileInput, *, deadline, correlation_id) -> CompileOutcome
execute(input: ExecuteInput, *, deadline, correlation_id) -> ExecuteOutcome
```

Это концептуальная сигнатура. Не фиксируем sync/async Python до выбора server stack; продуктовый workflow может оставаться синхронным при async I/O внутри.

Client обязан:

- передавать явный deadline и cancellation; использовать версионированные protobuf stubs;
- проверять совместимость contract version, request/response digest correlation;
- переводить gRPC failures в typed client errors без потери retryability;
- ограничивать outbound/inbound message size; не логировать содержимое snapshot/портфеля;
- переиспользовать канал, предоставлять fake implementation для тестов Coordinator.

Client НЕ должен:

- валидировать формулы вместо Engine или иметь вторую реализацию compiler;
- менять единицы, заполнять пропуски, выбирать версии, перекалибровывать модель;
- самостоятельно пересобирать «устаревший» план, скрыто повторять workflow;
- превращать unsupported в success либо отсутствующие значения в ноль.

## 5. RPC CompilePlan

### CompilePlanRequest

| Поле | Содержание |
|---|---|
| contract_version | Версия API/семантического контракта |
| scenario_spec | Дата/время оценки, cutoff policy, horizon/step/calendar requirements, drivers/interventions |
| plan_spec | Selected module instances, параметры, явные port bindings, requested outputs |
| module_bundle | Точные ModuleSpecs, их versions/digests и field schemas; зависимости уже загружены Coordinator |
| admission_context | Утверждённый upstream допуск версий к этому workflow; см. раздел 10 |
| input_schema | Тип/оси/допустимые capabilities portfolio input; без обязательной загрузки исторических рядов |
| requested_limits | Верхние границы ресурса запуска; сервер может ужесточить, не молча расширить |

Не передавать «module id, найди latest», Python source или произвольные URL. Для MVP предпочтителен self-contained bundle. Параметры/defaults материализуются и проверяются при compile.

### CompilePlanResponse: oneof

- `compiled`: CompiledPlan, DataRequirements, effective limits, warnings;
- `rejected`: список Diagnostic, категория invalid_spec / unsupported / resource_limit.

CompiledPlan включает normalized AST/IR и порядок узлов, exact module/primitive versions и hashes, state layout, параметры, constraints для календаря/осей, RNG policy, output schema, requirements digest, engine compatibility profile, plan digest. Упоминания scenario/universe schema должны позволять проверить входные данные при bind.

Compile проверяет структурную поддерживаемость, но не обещает наличие данных. Проверки, зависящие от фактического universe, значений и fitted parameters, переносятся в bind. В ответе не писать «готов к запуску», пока snapshot не проверен.

### DataRequirements

Это машиночитаемый запрос, не свободный текст:

- requirement_id и input_port binding;
- series selector / instrument axis / portfolio-derived universe selector;
- event-time window, publication cutoff, revision selection policy;
- ожидаемые тип/семантика/единица/частота/календарь;
- minimum samples и требования к совместному пересечению рядов;
- max staleness, missing policy, разрешённые explicit transforms;
- calibration recipe/version и требования к обучающим данным;
- initial state/history: для каких полей, сколько лагов, в каких clock units.

Compiler не выбирает неявно FRED вместо EIA. Семантика источника/допустимых fallback задана спецификацией; Data Preparation выбирает только из разрешённого. Если universe окончательно определяется portfolio snapshot, selector явно ссылается на эту ось, а bind проверяет каждую позицию.

## 6. RPC ExecutePlan

### ExecutePlanRequest

- `compiled_plan`: self-contained переносимый артефакт, не ephemeral plan_id;
- `prepared_snapshot`: типизированные inputs и calibration artifacts, initial history, resolved calendar, provenance, snapshot digest;
- `execution_options`: разрешённые settings RNG, trace/detail и output budget. Нельзя менять параметры модели, topology, horizon и policies относительно compiled plan. Варианты исполнения либо заранее разрешены планом, либо требуют нового compile.

Digest snapshot включает значения и семантические metadata, а не только CSV. В wire types используем конкретные records/tensors/oneof values; не превращаем весь контракт в google.protobuf.Struct или произвольный JSON. Канонические правила чисел/дат/массивов для hash фиксируются отдельно.

### Проверки до вычислений

1. Поддерживаемые версии artifact/IR/primitives; целостность всех digests.
2. Ограниченный semantic verification плана: типы и связи IR, current-step DAG, состояния, ресурсные границы. Клиентский hash не доказывает, что artifact действительно выпущен compiler.
3. Snapshot соответствует requirement IDs, значениям портов, осей и версий схемы.
4. PIT cutoff/provenance/revisions, разрешённые transforms, полное обязательное покрытие.
5. Calibration provenance и diagnostics, initial history, actual calendar.
6. Принятые effective limits и output-size estimate не превышены.

Для MVP переносимый план перепроверяется по уже включённым definitions, без запросов Registry и без смены версий. Позже можно использовать подписанные engine artifacts для ускорения, но подпись сама не отменяет проверок данных/ресурсов и совместимости runtime.

### ExecutePlanResponse: oneof

- `completed`: ExecutionResult;
- `rejected`: bind/compatibility/unsupported/insufficient_data diagnostics, вычислений ещё нет;
- `failed`: runtime/numerical/resource diagnostics, полноценного результата нет.

ExecutionResult: plan/snapshot/execution-bundle digests, effective seed/RNG profile, engine/numeric environment, траектория по датам/активам, lineage references, проверенные инварианты, coverage и warnings. Без Portfolio Risk Report, DB primary key и обещания долговременного хранения.

Actual/evaluation series в model worker не передаются. Историческое сравнение выполняет отдельный этап Simulation Service. Результат должен существовать даже при отсутствии фактического будущего.

## 7. Stateless Engine и переносимый план

CompilePlan не должен выдавать только handle в RAM: Execute может попасть на другую реплику или выполняться после рестарта. Передача self-contained CompiledPlan сохраняет stateless-свойство и отсутствие БД.

Серверный content-addressed cache допустим как оптимизация, не источник истины. Cache miss не меняет ответ и не разрешает версии заново. Не обещаем «Engine помнит compile».

Для MVP bounded unary requests/responses. Устанавливаются max bundle/snapshot/result bytes и max concurrency; превышение отвергается до OOM. Не передавать один только объектный URL, который worker должен скачать. Если измерения покажут, что snapshots/trajectories не помещаются, отдельно проектировать chunked upload/streaming или staging в API-процессе; это расширение, не скрытая внешняя интеграция внутри interpreter.

## 8. Ошибки и повторные вызовы

Diagnostic: phase, code, message, module_instance_id/node_id/port, path/step при наличии, expected/actual summary, causes. Сообщения bounded, без сырых credentials и полного содержимого входов.

- Валидный запрос, который compiler/binder отверг по доменной причине, получает типизированный rejected outcome в успешном RPC.
- Невалидный wire envelope — INVALID_ARGUMENT; authentication/authorization — UNAUTHENTICATED/PERMISSION_DENIED; очередь/серверный capacity limit — RESOURCE_EXHAUSTED; deadline/cancellation/unavailable — соответствующие gRPC status.
- Numeric invariant/non-convergence в запущенном расчёте — typed failed, не fabricated success. Неожиданная ошибка сервера — INTERNAL с безопасным correlation reference, не stack trace.
- Нельзя полагаться на получение failed response после deadline: канал мог закрыться до доставки. Это transport failure с неизвестным фактом завершения, а не доказательство «не запускалось».

Compile — чистая операция; bounded retry при UNAVAILABLE возможен в пределах общего deadline. Execute не имеет внешних side effects, но повтор дорог и может дублировать CPU. В MVP автоматический retry Execute после отправки отключён. Coordinator явно решает повторить тот же bundle; новый root seed не выбирается скрыто. Exactly-once без durable state не обещать.

correlation_id — трассировка, не DB run_id и не механизм deduplication. Run ID/сохранение/статусы пользовательского запуска принадлежат Simulation Service.

## 9. Что остаётся за пределами Engine

- Scenario Agent: перевод запроса в Document и подбор моделей.
- Module Registry / Coordinator: получение версий и пользовательский допуск к ним.
- Data Preparation: загрузка и нормализация разрешённых источников, подготовка immutable snapshot.
- Калибровка MVP: Data Preparation вызывает доверенную версионированную calibration library и передаёт артефакт с lineage. Engine проверяет данные/метаданные и пригодность параметров. Метаданные не доказывают честность произвольного внешнего фиттера: prep здесь доверенный компонент.
- Если требуется самостоятельно вычислять fit внутри Engine, его нужно включить отдельной calibration stage/primitives и передавать training snapshot. Не смешивать два режима неявно.
- Portfolio Risk: stress/base deltas, worst gap/date, position contributions, условные distribution metrics только при корректной stochastic-модели.
- Result Delivery: сборка RunResult, сериализация для UI, сохранение согласно схеме.

## 10. Два конфликта, которые нужно решить до реализации

### A. «Код модуля» на схеме против декларативного ModuleSpec

Схема говорит, что Builder генерирует код, Registry хранит код и контракт, Coordinator загружает код. Строгая DSL-модель означает другой payload: AST/ModuleSpec, а не исполняемый Python.

Рекомендация: трактовать «код» как декларативную программу; уточнить подписи схемы после согласования. Если пользовательский Python обязателен, это отдельный plugin execution profile с другой моделью изоляции и более слабыми гарантиями анализа зависимостей/leakage. Не обещать одинаковые гарантии обоим режимам.

### B. UNVERIFIED для текущего прогона

На схеме: UNVERIFIED — текущий прогон, AUTO_VERIFIED — review/tests, DEVELOPER_APPROVED — новые прогоны; агент не может сам повышать допуск.

Engine проверяет DSL/type/resource safety независимо от статуса. Но admission — отдельная авторизационная политика, не вывод из успешной компиляции. В MVP Coordinator/Registry являются доверенным authority; admission_context — assertion только от аутентифицированного внутреннего caller, не пользовательский bool `approved=true`. Compiler не обращается в Registry.

Нужны явные правила: кто разрешает UNVERIFIED current-run, чем ограничен scope, можно ли выдавать такой результат пользователю и как маркировать evidence. В строгом профиле даже approved версия не получает право выполнять arbitrary Python. Transport credentials остаются в API adapter; вычислительный worker их не получает.

## 11. Минимальные проверки интеграции

1. Coordinator вызывает compile до data prep и не делает prep для rejected plan.
2. Клиент и сервис проходят protobuf round-trip; ошибки/oneof исходы не теряются.
3. Compile на одной реплике, execute после рестарта/на другой — тот же результат.
4. Подмена плана/snapshot/primitive version или несовместимый IR отвергаются.
5. Missing/PIT-invalid/calibration-invalid snapshot не запускает worker.
6. Worker не может читать сеть/секреты; не имеет Registry/Market Data handles.
7. Deadline/cancel реально освобождает worker и quota; oversized inputs не вызывают OOM.
8. Future/evaluation mutation и поздние ревизии не меняют модельную траекторию; отдельные запуски изолированы.
9. Fixed bundle/seed выполняет обещанную replay-гарантию.
10. Доступный в чистом checkout small fixture проходит весь Compile → Prep → Execute → Risk путь без внешних API.

## 12. Порядок реализации после согласования

1. Утвердить DSL-only профиль, admission и calibration ownership; semantic schemas и compatibility/hash rules.
2. Зафиксировать protobuf `proto/simulation_engine/v1` и domain types, затем conformance fixtures.
3. Реализовать Compiler + Binder + Interpreter как внутреннюю библиотеку Engine без транспорта.
4. Добавить gRPC adapter/supervisor, затем Engine Client и fake client в Simulation Service.
5. Подключить Coordinator/Data Preparation/Risk и offline end-to-end fixture. Существующий MVP сохранять до проверяемой замены.

Не добавлять в этот этап очередь, broker, отдельный engine DB, mutable plan store, arbitrary plugins и автоматическую генерацию численных primitives.
