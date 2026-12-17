"""F044 调度中心核心测试（纯逻辑，fake executor，不依赖网络/DB）。"""
import threading
import time

from ai_shadowbot.dispatch_center import (
    DispatchCenter,
    WorkerAgent,
    WORKER_IDLE,
    WORKER_BUSY,
    WORKER_OFFLINE,
    JOB_DONE,
    JOB_NO_WORKER,
    JOB_DISPATCHED,
)


def _fake_executor(wf):
    return {
        "success": True,
        "final_state": "SUCCESS",
        "node_count": len(wf.get("nodes", [])),
    }


def _wf():
    return {
        "id": "wf1",
        "nodes": [
            {"id": "start", "type": "start"},
            {"id": "end", "type": "end"},
        ],
    }


def _worker(wid, caps=None, executor=None):
    return WorkerAgent(
        id=wid,
        name=f"worker-{wid}",
        capabilities=caps or [],
        address="local",
        executor_fn=executor or _fake_executor,
    )


# ---------------------------------------------------------------------------
# 注册 / 心跳 / 注销
# ---------------------------------------------------------------------------

def test_register_and_list():
    c = DispatchCenter()
    c.register(_worker("w1", ["ocr"]))
    c.register(_worker("w2"))
    workers = c.list_workers()
    assert len(workers) == 2
    ids = {w["id"] for w in workers}
    assert ids == {"w1", "w2"}
    w1 = c.get_worker("w1")
    assert w1["status"] == WORKER_IDLE
    assert w1["capabilities"] == ["ocr"]


def test_unregister_and_missing():
    c = DispatchCenter()
    c.register(_worker("w1"))
    assert c.unregister("w1") is True
    assert c.get_worker("w1") is None
    assert c.unregister("nope") is False
    assert c.get_job("missing") is None


def test_heartbeat_revives_offline():
    c = DispatchCenter(heartbeat_timeout=0.05)
    c.register(_worker("w1"))
    c._workers["w1"].status = WORKER_OFFLINE
    c._workers["w1"].last_heartbeat = time.time() - 10
    assert c.heartbeat("w1") is True
    assert c.get_worker("w1")["status"] == WORKER_IDLE
    assert c.heartbeat("ghost") is False


# ---------------------------------------------------------------------------
# 选择与派发
# ---------------------------------------------------------------------------

def test_pick_worker_none_when_empty():
    c = DispatchCenter()
    assert c.pick_worker() is None


def test_pick_worker_excludes_busy():
    c = DispatchCenter()
    c.register(_worker("w1"))
    c.register(_worker("w2"))
    c._workers["w1"].status = WORKER_BUSY  # 手动置忙
    picked = c.pick_worker()
    assert picked is not None
    assert picked.id == "w2"


def test_submit_no_worker():
    c = DispatchCenter()
    job = c.submit(_wf())
    assert job.status == JOB_NO_WORKER
    assert job.worker_id is None


def test_submit_dispatches_and_completes():
    c = DispatchCenter()
    c.register(_worker("w1"))
    job = c.submit(_wf())
    assert job.worker_id == "w1"  # 已被派发到 w1
    final = c.wait_for_job(job.job_id, timeout=3)
    assert final is not None
    assert final["status"] == JOB_DONE
    assert final["success"] is True
    assert final["result"]["node_count"] == 2
    # worker 回报后回到 idle，可再接任务
    assert c.get_worker("w1")["status"] == WORKER_IDLE


def test_job_intermediate_dispatched_state():
    """用受控（阻塞）executor 确定性观测 dispatched 中间态。"""
    evt = threading.Event()

    def _slow(wf):
        evt.wait(timeout=2)
        return {"success": True}

    c = DispatchCenter()
    c.register(_worker("w1", executor=_slow))
    job = c.submit(_wf())
    assert job.status == JOB_DISPATCHED
    assert job.worker_id == "w1"
    # worker 线程仍阻塞中，任务保持 dispatched
    snap = c.get_job(job.job_id)
    assert snap["status"] == JOB_DISPATCHED
    evt.set()
    final = c.wait_for_job(job.job_id, timeout=3)
    assert final["status"] == JOB_DONE


def test_worker_reuse_after_done():
    c = DispatchCenter()
    c.register(_worker("w1"))
    j1 = c.submit(_wf())
    c.wait_for_job(j1.job_id, timeout=3)
    j2 = c.submit(_wf())
    assert j2.worker_id == "w1"  # 复用同一 worker
    assert c.wait_for_job(j2.job_id, timeout=3)["status"] == JOB_DONE


def test_capability_preference():
    c = DispatchCenter()
    c.register(_worker("w_ocr", ["ocr"]))
    c.register(_worker("w_plain", []))
    # 需要 ocr：优先选 w_ocr
    picked = c.pick_worker(["ocr"])
    assert picked is not None
    assert picked.id == "w_ocr"


def test_capability_soft_fallback():
    # 能力为"优先"而非硬约束：无匹配能力时退化为任意 idle
    c = DispatchCenter()
    c.register(_worker("w_plain", []))
    picked = c.pick_worker(["ocr"])  # 没有 ocr worker
    assert picked is not None
    assert picked.id == "w_plain"


# ---------------------------------------------------------------------------
# 心跳失联清理 + reaper
# ---------------------------------------------------------------------------

def test_prune_stale_marks_offline():
    c = DispatchCenter(heartbeat_timeout=0.05)
    c.register(_worker("w1"))
    c._workers["w1"].last_heartbeat = time.time() - 1.0
    marked = c.prune_stale()
    assert marked == ["w1"]
    assert c.get_worker("w1")["status"] == WORKER_OFFLINE


def test_prune_stale_protects_busy():
    c = DispatchCenter(heartbeat_timeout=0.05)
    c.register(_worker("w1"))
    c._workers["w1"].status = WORKER_BUSY
    c._workers["w1"].current_job_id = "job_x"
    c._workers["w1"].last_heartbeat = time.time() - 1.0
    marked = c.prune_stale()
    assert marked == []  # 执行中受保护，不掉线
    assert c.get_worker("w1")["status"] == WORKER_BUSY


def test_reaper_thread_prunes():
    c = DispatchCenter(heartbeat_timeout=0.05)
    c.register(_worker("w1"))
    c._workers["w1"].last_heartbeat = time.time() - 1.0
    c.start_reaper(interval=0.02)
    try:
        time.sleep(0.2)
    finally:
        c.stop_reaper()
    assert c.get_worker("w1")["status"] == WORKER_OFFLINE


# ---------------------------------------------------------------------------
# 异常兜底
# ---------------------------------------------------------------------------

def test_executor_exception_reported_as_failure():
    def _boom(wf):
        raise RuntimeError("kaboom")

    c = DispatchCenter()
    c.register(_worker("w1", executor=_boom))
    job = c.submit(_wf())
    final = c.wait_for_job(job.job_id, timeout=3)
    assert final["status"] == JOB_DONE
    assert final["success"] is False
    assert "kaboom" in final["result"].get("error", "")
