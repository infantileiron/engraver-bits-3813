PROFILE = {
    "title": "溪纹标牌坊·雕刻刀尖再研分线",
    "direction": "极端随机树多类判别",
    "summary": "溪纹标牌坊为两条室内导向牌雕刻线回收刀尖。刀具班用木质余料试刻和刀尖显微测量判定哪些刀尖值得再研，哪些复测夹持，哪些退库报废。",
    "method": "以来源班次整组留出训练 ExtraTrees 多类分类器。输入含材料类别、圆角、崩边、切槽力增幅、跳动和已再研次数。给未知材料、参考跨度外样本及置信度不足者单独派复验，模型候选在可分配再研分钟内排班。",
    "fields": {
        "shift_lot": "category", "material": "category", "radius_um": "number",
        "chip_um": "number", "force_rise_pct": "number", "runout_um": "number",
        "cycles": "number", "disposition": "optional_category",
    },
    "options": {
        "confidence_min": "允许自动分线的最小票率，默认 0.58，范围 0.34–0.95",
        "bench_minutes": "本班可用于再研的分钟数，整数 0–180，默认 11",
    },
    "workflow": [
        "08:00 刀具班从 tip_offcut_nov.csv 导入历班试刻和当班 7 支待查刀尖。",
        "08:15 显微工位登记圆角、最大崩边及端跳，台架回传切槽力增幅。",
        "08:25 参考样本按班次整组留出，查看三类准确率和误判工位。",
        "08:30 检查 RG-P01 与 RG-P02 的 11 分钟再研名额，并接受超额刀尖顺延。",
        "08:40 RG-P03 回夹持台复测，RG-P04 进入磨耗超限报废复核，RG-P05 的材料需要补标样。",
        "09:00 班长复核分线清单，下游工位执行再研并把复刻样留档。",
        "再研工位凭签发清单导出的 regrind_id 回传复测：只接受已再研事件的样本，"
        "同一回执重试幂等、同一再研事件不重复计样；同一刀尖再次再研生成新事件与新样本。",
        "开班前按材料×崩边段核对复测覆盖（低/中/高崩边），复测集中在中段而候选含高崩边"
        "刀尖时，缺高崩边等样本类别的材料在 next-shift 清单中转刀具班人工复判并写明缺类；"
        "复测是选择性小样本，不计算全体准确率；截止后晚到的记录只进入之后的下一班清单。",
        "班长签发下一班清单后可导出 CSV 给工位，导出文件携带 regrind_id 供下一轮回传。",
    ],
    "retest_loop": {
        "callback": "POST /api/retests（body.receipt_id 或 Idempotency-Key 头做批次幂等）",
        "regrind_ledger": "GET /api/regrinds（签发时为每个本班再研条目生成 regrind_id）",
        "samples": "GET /api/retests/samples、GET /api/retests/batches",
        "next_board": "POST /api/shift-boards {run_id, target_shift?, cutoff_at?, bench_minutes?}",
        "board_review": "POST /api/shift-boards/{board_id}/review {decision, note}",
        "board_export": "GET /api/shift-boards/{board_id}/export（approved 后）",
        "scope_rule": "再研工位只回传已再研刀尖；每条样本绑定唯一再研事件，再次再研不回填旧样本",
        "accuracy_rule": "复测为选择性小样本，只做材料×测量段覆盖统计，不得当作全体准确率",
        "late_rule": "按 board.cutoff_at 过滤；已签发清单为快照，晚到记录只进入下一班之后的清单",
        "manual_gate": "候选所在崩边段缺少同段复测样本时，条目转刀具班人工复判并列出缺失样本类别",
        "chip_bands": [
            {"code": "chip_low", "label": "低崩边段", "range": "chip_um < 20 μm"},
            {"code": "chip_mid", "label": "中崩边段", "range": "20 ≤ chip_um < 35 μm"},
            {"code": "chip_high", "label": "高崩边段", "range": "chip_um ≥ 35 μm"},
        ],
        "min_samples_per_band": 1,
    },
}
