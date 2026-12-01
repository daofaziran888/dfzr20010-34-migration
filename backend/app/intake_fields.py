from pydantic import BaseModel, ConfigDict, Field


class Intake(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class SportEventInput(Intake):
    '赛程主管在比赛项目中核对项目名称和组别分类，由负责人执行登记赛项。'
    field_1: str = Field(
        alias='项目名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='组别分类',
        min_length=1,
    )
    field_3: str = Field(
        alias='场地需求',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='裁判人数',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class VenuePlanInput(Intake):
    '赛程主管在场地规划中核对待确认场地和容纳人数，由负责人执行确认场地。'
    field_1: str = Field(
        alias='场地名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='容纳人数',
        min_length=1,
    )
    field_3: str = Field(
        alias='设施配置',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='可用时段',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class MatchSlotInput(Intake):
    '赛程主管在场次编排中核对核对待确认场次和比赛时间，由负责人执行发布赛程。'
    field_1: str = Field(
        alias='所属赛项',
        min_length=1,
    )
    field_2: str = Field(
        alias='比赛时间',
        min_length=1,
    )
    field_3: str = Field(
        alias='对阵双方',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='裁判安排',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class TeamRosterInput(Intake):
    '赛程主管在代表队名册中核对代表队名称和参赛项目，由负责人执行审核名册。'
    field_1: str = Field(
        alias='代表队名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='领队姓名',
        min_length=1,
    )
    field_3: str = Field(
        alias='队员人数',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='参赛项目',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class AthleteInput(Intake):
    '赛程主管在运动员登记中核对姓名和参赛号码，由负责人执行登记运动员。'
    field_1: str = Field(
        alias='姓名',
        min_length=1,
    )
    field_2: str = Field(
        alias='所属队伍',
        min_length=1,
    )
    field_3: str = Field(
        alias='参赛号码',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='报名项目',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class RefereeInput(Intake):
    '裁判组在裁判调度中核对裁判姓名和执裁项目，由负责人执行安排执裁。'
    field_1: str = Field(
        alias='裁判姓名',
        min_length=1,
    )
    field_2: str = Field(
        alias='执裁项目',
        min_length=1,
    )
    field_3: str = Field(
        alias='资格等级',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='可执裁时段',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class ScoreEntryInput(Intake):
    '裁判组在成绩录入中核对对应场次和得分，由负责人执行录入成绩。'
    field_1: str = Field(
        alias='对应场次',
        min_length=1,
    )
    field_2: str = Field(
        alias='参赛方',
        min_length=1,
    )
    field_3: str = Field(
        alias='得分',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='排名',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class RankingInput(Intake):
    '赛程主管在排名计算中核对排名规则和当前排名，由负责人执行确认排名。'
    field_1: str = Field(
        alias='计算依据',
        min_length=1,
    )
    field_2: str = Field(
        alias='排名规则',
        min_length=1,
    )
    field_3: str = Field(
        alias='当前排名',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='计算时间',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class ProtestInput(Intake):
    '裁判组在申诉处理中核对申诉方和争议场次，由负责人执行仲裁申诉。'
    field_1: str = Field(
        alias='申诉方',
        min_length=1,
    )
    field_2: str = Field(
        alias='争议场次',
        min_length=1,
    )
    field_3: str = Field(
        alias='申诉理由',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='仲裁结果',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )
    field_9: str | None = Field(
        alias='赛区',
        default=None,
    )


class AwardInput(Intake):
    '赛程主管在奖项设置中核对奖项名称和颁发对象，由负责人执行确认奖项。'
    field_1: str = Field(
        alias='奖项名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='奖励类别',
        min_length=1,
    )
    field_3: str = Field(
        alias='颁发对象',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='颁奖顺序',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class TimelineInput(Intake):
    '赛程主管在赛程时间线中核对节点名称和开始时间，由负责人执行确认节点。'
    field_1: str = Field(
        alias='节点名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='开始时间',
        min_length=1,
    )
    field_3: str = Field(
        alias='结束时间',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='关联场次',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class EquipmentInput(Intake):
    '赛程主管在器材准备中核对器材名称和准备状态，由负责人执行核验器材。'
    field_1: str = Field(
        alias='器材名称',
        min_length=1,
    )
    field_2: str = Field(
        alias='所需数量',
        min_length=1,
    )
    field_3: str = Field(
        alias='准备状态',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='负责人员',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class VolunteerInput(Intake):
    '赛程主管在志愿者分配中核对姓名和服务岗位，由负责人执行分配岗位。'
    field_1: str = Field(
        alias='姓名',
        min_length=1,
    )
    field_2: str = Field(
        alias='服务岗位',
        min_length=1,
    )
    field_3: str = Field(
        alias='服务时段',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='培训情况',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class MediaBroadcastInput(Intake):
    '赛程主管在转播协调中核对转播场次和转播平台，由负责人执行确认转播。'
    field_1: str = Field(
        alias='转播场次',
        min_length=1,
    )
    field_2: str = Field(
        alias='转播平台',
        min_length=1,
    )
    field_3: str = Field(
        alias='机位数量',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='解说人员',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class ContingencyInput(Intake):
    '赛程主管在应急预案中核对预案场景和启动条件，由负责人执行确认预案。'
    field_1: str = Field(
        alias='预案场景',
        min_length=1,
    )
    field_2: str = Field(
        alias='启动条件',
        min_length=1,
    )
    field_3: str = Field(
        alias='执行步骤',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='联络人员',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class CertificateInput(Intake):
    '赛程主管在证书印制中核对证书类型和获得者，由负责人执行确认印制。'
    field_1: str = Field(
        alias='证书类型',
        min_length=1,
    )
    field_2: str = Field(
        alias='获得者',
        min_length=1,
    )
    field_3: str = Field(
        alias='印制数量',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='发放日期',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class SummaryInput(Intake):
    '赛程主管在赛后总结中核对报告标题和审核状态，由负责人执行签发总结。'
    field_1: str = Field(
        alias='报告标题',
        min_length=1,
    )
    field_2: str = Field(
        alias='编写人',
        min_length=1,
    )
    field_3: str = Field(
        alias='提交日期',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='审核状态',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


class LegacyInput(Intake):
    '赛程主管在赛果归档中核对归档类型和关联赛项，由负责人执行归档。'
    field_1: str = Field(
        alias='归档类型',
        min_length=1,
    )
    field_2: str = Field(
        alias='关联赛项',
        min_length=1,
    )
    field_3: str = Field(
        alias='归档日期',
        min_length=1,
    )
    field_4: str | None = Field(
        alias='保存方式',
        default=None,
    )
    field_5: str | None = Field(
        alias='登记编号',
        default=None,
    )
    field_6: str | None = Field(
        alias='负责人',
        default=None,
    )
    field_7: str | None = Field(
        alias='生效版本',
        default=None,
    )
    field_8: str | None = Field(
        alias='备注说明',
        default=None,
    )


PAYLOADS = {
    'sport_event': SportEventInput,
    'venue_plan': VenuePlanInput,
    'match_slot': MatchSlotInput,
    'team_roster': TeamRosterInput,
    'athlete': AthleteInput,
    'referee': RefereeInput,
    'score_entry': ScoreEntryInput,
    'ranking': RankingInput,
    'protest': ProtestInput,
    'award': AwardInput,
    'timeline': TimelineInput,
    'equipment': EquipmentInput,
    'volunteer': VolunteerInput,
    'media_broadcast': MediaBroadcastInput,
    'contingency': ContingencyInput,
    'certificate': CertificateInput,
    'summary': SummaryInput,
    'legacy': LegacyInput,
}
