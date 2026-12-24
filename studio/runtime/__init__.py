# -*- coding: utf-8 -*-
"""运行时层（P3）：事件流 EventHub、统一任务调度器 JobScheduler、GPU 租约 GpuArbiter、成片画质门检 clip_qc。

依赖方向：runtime → core / adapters / domain；不 import legacy 或 api。
"""