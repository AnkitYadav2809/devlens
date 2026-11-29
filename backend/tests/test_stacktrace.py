from app.debugging import stacktrace
from app.knowledge.retrieval import best_frame_chunk

PYTHON = """Traceback (most recent call last):
  File "/usr/lib/python3.12/site-packages/starlette/routing.py", line 74, in app
    response = await func(request)
  File "/srv/checkout/app/services/payments.py", line 88, in charge
    pool.acquire(timeout=5)
  File "/srv/checkout/app/db/pool.py", line 41, in acquire
    raise PoolTimeout("no free connection")
app.db.pool.PoolTimeout: no free connection after 5s
"""

NODE = """TypeError: Cannot read properties of undefined (reading 'id')
    at getUser (/app/src/users/service.ts:42:17)
    at async handler (/app/src/routes/users.ts:12:5)
    at Layer.handle (/app/node_modules/express/lib/router/layer.js:95:5)
"""

JAVA = """Exception in thread "main" java.lang.IllegalStateException: wrapper
    at com.acme.pay.PaymentController.pay(PaymentController.java:31)
    at org.springframework.web.servlet.FrameworkServlet.service(FrameworkServlet.java:897)
Caused by: java.sql.SQLTimeoutException: query timed out
    at com.acme.pay.repo.LedgerRepository.save(LedgerRepository.java:57)
"""

GO = """panic: runtime error: index out of range [3] with length 3

goroutine 1 [running]:
main.parse(...)
\t/home/dev/svc/internal/parser/parse.go:27 +0x1d
main.main()
\t/home/dev/svc/cmd/main.go:12 +0x45
"""


def test_python_trace_innermost_project_frame_first():
    trace = stacktrace.parse(PYTHON)
    assert trace.language == "python"
    assert trace.exception == "app.db.pool.PoolTimeout"
    assert trace.message == "no free connection after 5s"
    assert [f.app for f in trace.frames] == [False, True, True]
    targets = stacktrace.frame_targets(PYTHON)
    assert [(f.path, f.line) for f in targets] == [("/srv/checkout/app/db/pool.py", 41), ("/srv/checkout/app/services/payments.py", 88)]


def test_python_trace_read_by_ocr_with_curly_quotes():
    noisy = 'File “/srv/app/main.py” , line 9, in run\nValueError: bad input'
    trace = stacktrace.parse(noisy)
    assert trace.frames[0].path == "/srv/app/main.py" and trace.frames[0].line == 9
    assert trace.exception == "ValueError"


def test_node_trace():
    trace = stacktrace.parse(NODE)
    assert trace.language == "javascript"
    assert trace.exception == "TypeError"
    assert trace.frames[0].path == "/app/src/users/service.ts" and trace.frames[0].line == 42
    assert trace.frames[2].app is False  # node_modules


def test_java_trace_prefers_caused_by_and_builds_paths():
    trace = stacktrace.parse(JAVA)
    assert trace.language == "java"
    assert trace.exception == "java.sql.SQLTimeoutException"
    assert trace.frames[0].path == "com/acme/pay/PaymentController.java"
    assert trace.frames[1].app is False  # Spring
    assert trace.frames[2].path == "com/acme/pay/repo/LedgerRepository.java"


def test_go_panic():
    trace = stacktrace.parse(GO)
    assert trace.language == "go"
    assert trace.message.startswith("runtime error: index out of range")
    assert trace.frames[0].path == "/home/dev/svc/internal/parser/parse.go"
    assert trace.frames[0].function == "main.parse"


def test_no_trace_in_plain_text():
    assert stacktrace.parse("Checkout is slow since the deploy, why?") is None
    assert stacktrace.frame_targets("") == []


def test_summary_lists_exception_and_project_frames():
    text = stacktrace.summarize(stacktrace.parse(PYTHON))
    assert text.splitlines()[0] == "app.db.pool.PoolTimeout: no free connection after 5s"
    assert "at /srv/checkout/app/db/pool.py:41 in acquire" in text
    assert "starlette" not in text


def test_frame_finds_the_chunk_holding_its_line_in_the_best_matching_file():
    frame = stacktrace.Frame(path="/srv/checkout/app/db/pool.py", line=41)
    candidates = [
        ("a", "File: tools/pool.py (lines 1-80)\n..."),        # same name, other folder
        ("b", "File: app/db/pool.py (lines 1-30)\n..."),       # right file, wrong lines
        ("c", "File: app/db/pool.py (lines 31-70)\n..."),      # right file and lines
        ("d", "Notes about app/db/pool.py (lines 31-70)"),     # not a code chunk
    ]
    assert best_frame_chunk(frame, candidates) == "c"
    assert best_frame_chunk(stacktrace.Frame(path="x/other.py", line=5), candidates) is None
