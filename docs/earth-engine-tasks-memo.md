# Earth Engine Task 后续讨论

GEE Code Editor 通过 Tasks 管理脚本提交的批处理任务，例如影像导出。一个脚本可以生成多个导出任务。地图预览和短时计算使用交互式环境，长耗时、大数据量的导入或导出可以走 GEE 批处理队列。[Earth Engine 处理环境](https://developers.google.com/earth-engine/guides/processing_environments)

后续需要决定工作台如何呈现一次 Agent 运行、它发起的 GEE 批处理，以及各个任务交付的产物。可以评估让用户在运行详情看到对应的 GEE 任务状态，并从历史返回查看进度、失败原因和产物。重点讨论这几项。

- 用户什么时候确认导出，以及如何在确认前查看范围、分辨率、格式和目的地。
- 同一次 Agent 运行发起多个导出时，怎样分别跟踪排队、运行、完成、失败和取消。重试时如何避免重复导出。
- 页面关闭、授权过期或切换项目后，怎样恢复查看。提交时记录所属账号、GEE Project、输入和参数版本，以及对应的 GEE operation ID。
- 是否支持从脚本生成或引用任务，以及工作台是否需要展示用户在 GEE Code Editor 中创建的任务。

登录阶段采用 Earth Engine 只读授权。批量导出及目的地所需授权，在确定上述产品行为时一并讨论。[Earth Engine 授权范围](https://developers.google.com/earth-engine/guides/auth#details_on_scopes)
