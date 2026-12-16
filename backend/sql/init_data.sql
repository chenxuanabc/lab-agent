-- =============================================================
-- 智能实验室预约系统 - 演示数据初始化脚本 (MySQL 8.0+)
-- 使用前提：已启动后端自动建表（或已创建 lab_agent 库及表结构）
-- 特点：幂等设计，按名称判重，重复执行不会产生重复数据
-- =============================================================

SET NAMES utf8mb4;
USE lab_agent;

-- -------------------------------------------------------------
-- 1. 初始化实验室数据（7 间开放 + 1 间关闭）
-- -------------------------------------------------------------
INSERT INTO labs (name, location, capacity, open_time, close_time, description, img, status, create_time, update_time)
SELECT * FROM (
    SELECT '人工智能计算实验室' AS name, '信息楼 A301' AS location, 40 AS capacity, '08:00' AS open_time, '22:00' AS close_time,
           '配备高性能 GPU 计算节点与深度学习开发环境，支持大模型训练、计算机视觉及自然语言处理实验。' AS description, NULL AS img, 1 AS status, NOW() AS create_time, NOW() AS update_time
    UNION ALL
    SELECT '嵌入式与物联网实验室', '信息楼 B205', 35, '08:30', '21:30',
           '面向单片机、ARM、FPGA 与传感器网络课程及学科竞赛，提供完整硬件调试仪器。', NULL, 1, NOW(), NOW()
    UNION ALL
    SELECT '机器人与智能制造实验室', '工程训练中心 102', 25, '08:30', '21:00',
           '支持机械臂运动控制、SLAM 导航小车、3D 打印快速成型与结构测试。', NULL, 1, NOW(), NOW()
    UNION ALL
    SELECT '网络安全与攻防实验室', '信息楼 C402', 45, '09:00', '22:00',
           '隔离内网靶场环境，支持渗透测试、流量分析、密码学与 CTF 攻防演练。', NULL, 1, NOW(), NOW()
    UNION ALL
    SELECT '生物医学工程实验室', '生命科学楼 305', 20, '08:00', '20:00',
           '涵盖分子生物学基础实验、细胞显微成像与生物电信号采集分析。', NULL, 1, NOW(), NOW()
    UNION ALL
    SELECT '数字媒体与 VR 交互实验室', '艺术科技楼 208', 30, '09:00', '21:00',
           '面向虚拟现实、动作捕捉、三维建模渲染与人机交互体验研发。', NULL, 1, NOW(), NOW()
    UNION ALL
    SELECT '无人机与智能感知实验室', '航空楼 105', 20, '08:30', '18:30',
           '室内安全网飞行测试区，支持飞控算法验证、集群编队与视觉避障研究。', NULL, 1, NOW(), NOW()
    UNION ALL
    SELECT '精密光学与物理实验室（升级改造）', '理学楼 108', 18, '08:00', '18:00',
           '光学平台与防震隔振室改造升级中，暂停对外预约。', NULL, 0, NOW(), NOW()
) AS tmp
WHERE NOT EXISTS (
    SELECT 1 FROM labs l WHERE l.name = tmp.name
);

-- -------------------------------------------------------------
-- 2. 初始化实验室设备数据（24 台正常 + 3 台维修）
--    自动按实验室名称关联 lab_id，不依赖自增 ID 起始值
-- -------------------------------------------------------------
INSERT INTO equipments (lab_id, name, description, img, spec, quantity, status, create_time, update_time)
SELECT l.id, tmp.name, tmp.description, NULL, tmp.spec, tmp.quantity, tmp.status, NOW(), NOW()
FROM (
    -- 人工智能计算实验室
    SELECT '人工智能计算实验室' AS lab_name, 'NVIDIA RTX 4090 工作站' AS name, '适用于深度学习训练与推理实验' AS description, '双卡 RTX 4090 24GB / 128GB RAM' AS spec, 6 AS quantity, 1 AS status
    UNION ALL SELECT '人工智能计算实验室', 'A100 GPU 计算服务器', '支持大规模模型分布式训练', '8×A100 80GB SXM4', 2, 1
    UNION ALL SELECT '人工智能计算实验室', '深度学习边缘开发套件', '用于嵌入式视觉与机器人推理', 'Jetson AGX Orin 64GB', 10, 1
    UNION ALL SELECT '人工智能计算实验室', '高速固态存储阵列', '数据集高速读写共享存储', 'NVMe RAID 100TB', 2, 1

    -- 嵌入式与物联网实验室
    UNION ALL SELECT '嵌入式与物联网实验室', '数字存储示波器', '信号波形采集与协议分析', 'Rigol DS1104Z Plus 100MHz 4通道', 12, 1
    UNION ALL SELECT '嵌入式与物联网实验室', '逻辑分析仪', 'SPI/I2C/UART 总线抓包调试', 'Saleae Logic Pro 16', 8, 1
    UNION ALL SELECT '嵌入式与物联网实验室', '高精度数字万用表', '校准维修中，暂不可预约', 'Keysight 34461A 六位半', 6, 0
    UNION ALL SELECT '嵌入式与物联网实验室', '可编程直流稳压电源', '嵌入式开发板供电与电流监测', '双路 30V/5A', 15, 1

    -- 机器人与智能制造实验室
    UNION ALL SELECT '机器人与智能制造实验室', '六轴协作机械臂', '支持 ROS2 运动规划与视觉抓取', 'UR5e 负载 5kg', 3, 1
    UNION ALL SELECT '机器人与智能制造实验室', '高精度工业 3D 打印机', '支持 PLA/ABS/碳纤维耗材快速成型', 'Bambu Lab X1E', 4, 1
    UNION ALL SELECT '机器人与智能制造实验室', '激光雷达移动小车', '用于室内建图与自主导航实验', 'ROS2 + 2D/3D LiDAR', 6, 1
    UNION ALL SELECT '机器人与智能制造实验室', '桌面级激光切割机', '光路检修中，暂不可预约', 'CO2 60W 600×400mm', 2, 0

    -- 网络安全与攻防实验室
    UNION ALL SELECT '网络安全与攻防实验室', '攻防靶场虚拟化主机', '支持一键部署多节点渗透靶场', '双路至强 / 256GB RAM', 4, 1
    UNION ALL SELECT '网络安全与攻防实验室', '千兆网络流量回放仪', '网络协议与入侵检测流量分析', '10Gbps 硬件抓包分析', 3, 1
    UNION ALL SELECT '网络安全与攻防实验室', '软件无线电设备', '无线通信安全与射频信号分析', 'HackRF One 1MHz-6GHz', 5, 1

    -- 生物医学工程实验室
    UNION ALL SELECT '生物医学工程实验室', '荧光倒置显微镜', '明场/荧光细胞成像观察', 'Olympus IX73', 3, 1
    UNION ALL SELECT '生物医学工程实验室', '实时荧光定量 PCR 仪', '温控模块维修中，暂不可预约', 'Bio-Rad CFX96', 2, 0
    UNION ALL SELECT '生物医学工程实验室', '高速冷冻离心机', '样品低温高速分离', '最高转速 15000 rpm', 4, 1
    UNION ALL SELECT '生物医学工程实验室', '多导生物电采集仪', '脑电与心电信号实验采集', 'EEG/ECG/EMG 16通道', 4, 1

    -- 数字媒体与 VR 交互实验室
    UNION ALL SELECT '数字媒体与 VR 交互实验室', '光学动作捕捉系统', '高精度人体与刚体动作捕捉', 'OptiTrack PrimeX 13 8摄像头', 1, 1
    UNION ALL SELECT '数字媒体与 VR 交互实验室', 'VR 一体机开发套件', 'XR 应用交互与空间计算测试', 'Meta Quest 3 / 512GB', 8, 1
    UNION ALL SELECT '数字媒体与 VR 交互实验室', '图形渲染工作站', 'Blender / Unreal Engine 实时渲染', 'RTX 4080 / 64GB / 4K 色准屏', 10, 1

    -- 无人机与智能感知实验室
    UNION ALL SELECT '无人机与智能感知实验室', '开源四旋翼研究平台', '自主避障与轨迹跟踪测试', 'PX4 飞控 + 双目视觉', 5, 1
    UNION ALL SELECT '无人机与智能感知实验室', '毫米波雷达感知模块', '室内目标检测与姿态估计', 'TI IWR6843 60GHz', 6, 1
    UNION ALL SELECT '无人机与智能感知实验室', '高帧率红外测温相机', '热成像巡检与多模态融合', '640×512 / 60Hz', 2, 1

    -- 精密光学与物理实验室（升级改造）
    UNION ALL SELECT '精密光学与物理实验室（升级改造）', '氦氖激光干涉仪', '光学精密测量实验', '632.8nm 稳频', 2, 1
    UNION ALL SELECT '精密光学与物理实验室（升级改造）', '光纤光谱仪', '材料吸收与发射光谱测量', '200-1100nm 高分辨率', 3, 1
) AS tmp
JOIN labs l ON l.name = tmp.lab_name
WHERE NOT EXISTS (
    SELECT 1 FROM equipments e WHERE e.lab_id = l.id AND e.name = tmp.name
);

-- -------------------------------------------------------------
-- 3. 可选：将已有 admin 账号角色设为管理员
-- -------------------------------------------------------------
-- UPDATE users SET role = 'admin' WHERE username = 'admin';
