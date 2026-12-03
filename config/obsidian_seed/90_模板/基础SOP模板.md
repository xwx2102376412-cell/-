---
title: "{{sop_title}}"
doc_type: sop
domain:
  - "{{domain}}"
source_refs:
  - "{{[[来源笔记名称]]}}"
timestamp_range: "{{HH:MM:SS - HH:MM:SS}}"
evidence_status: "{{source_supported | model_inferred | externally_verified | unverified}}"
review_status: "{{approved | pending_review | needs_verification}}"
created_at: "{{YYYY-MM-DD HH:mm}}"
updated_at: "{{YYYY-MM-DD HH:mm}}"
tags: []
---

# {{sop_title}}

## 1. 目标与产出物

- **操作目标**：{{执行完本流程后达成的明确结果}}
- **适用领域**：`{{domain}}`
- **来源依据**：[[{{来源笔记名称}}]] `[HH:MM:SS - HH:MM:SS]`

## 2. 前置条件与准备清单

- 环境/账号/工具要求：{{列出前置条件；切勿填入真实密码或 API Key}}
- 风险级别：{{低 / 中 / 高（涉及资金、删改数据、对外发布的操作必须人工复核）}}

## 3. 标准执行步骤

1. **步骤一** `[HH:MM:SS]`
   - 操作动作：{{精确描述界面路径、参数或核对项}}
   - 画面参考：{{如有关键帧截图则关联 `![[99_附件/...]]`}}
   - 预期结果：{{如何判断本步成功}}
2. **步骤二** `[HH:MM:SS]`
   - 操作动作：
   - 预期结果：

## 4. 常见异常与回退方案

| 异常现象 | 可能原因（标注来源支持或推断） | 处理与回退办法 |
| :--- | :--- | :--- |
| {{现象}} | {{原因}} | {{回退动作}} |

## 5. 审核与有效性备注

- **证据状态说明**：{{注明哪些步骤经画面逐字核实，哪些参数因平台改版需实操前复核}}
