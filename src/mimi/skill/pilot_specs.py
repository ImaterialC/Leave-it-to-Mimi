"""Reviewed English for the 10071810 pilot. Golden strings use slot_key names."""

REVISION = "1B.1"
DATABASE = "19d7c6d4499610cb846cdf1de142fd32148706ae1ab8aabfe7230b6ca7c66b90"
FILES = {
    "Character/KururuX.txt": "a395a5e23e6fd0ac82627df0cf58c7f818d10e0b8856fb6ed5c63bcab20d0eb0",
    "Character/DaringTact.txt": "91841e571ae0de47388a5a75bfe27250b1a35212193fc05af386496181c6c27a",
    "Character/AlmondEye.txt": "53ad97e43db814b52b1f1e9ffa1949df8b2ba17d83d8cec918cef52b2f7c6b43",
    "Character/GoldenShip.txt": "66c1b204111445f9bc03b44cf596023fe53fab5735768bf33e20d41276721015",
}

# Whole action contexts including hidden dependencies and target parameters.
OWNERS = {
    "u100201:main_skill_1:s1002002:default": "c037bda893da4569b0efb3cecd1db4e230f7ef707138acd43719828217b83993",
    "u100601:main_skill_1:s1006002:default": "23833b40fcda8fc812b3b7632845ad4386d3eb4994a6ed534eefdcc16deefa54",
    "u100901:main_skill_1:s1009002:default": "b92bff8f61235f1f2a4c186b4689c1492608e93fbff57f14d4e00952e0da9616",
    "u101201:main_skill_1:s1012002:default": "84ca35c5453df2c0a55360149d94e5a2098ab0935490c2652ddd81bb9fd699aa",
    "u101301:union_burst:s1013001:default": "bd37cf8250bbe5cdb1f403b5ba76606292cdec23b3c6cb8c2b35e6af384ded85",
    "u103601:union_burst:s1036001:default": "1331709bfd96a06fbf34db0442808fdf97522e93d1243761a873d972936b013b",
    "u103601:main_skill_1:s1036002:default": "496bcae15c87eff397ee5e3b32deac6f2a188ad633347f8349fa6111382672b3",
    "u103601:main_skill_evolution_1:s1036012:default": "22c3cae7e3f5f16f3773d189500cd607a4815983f1c40d651d94403165ee90d4",
    "u106001:main_skill_1:s1060002:default": "7b172fcd28a8084cf7b1c1e01e5134dfe05b6960b8157db1c1e1905eeeb4bed4",
    "u107801:union_burst:s1078001:default": "09ce8b93bad4ceef252d387e85dccd15c835d734fc118add273c80c8ed7242dc",
    "u107801:main_skill_1:s1078002:default": "dee5ad5ab4af21cf41829fa858e36d1f97bcc31077a6363449144033a0176158",
    "u109201:main_skill_1:s1092002:default": "b72408a211f51cddfcdd90fd31b1bcc7b754198492254ec2405fa44b8bd34e2d",
    "u110601:main_skill_2:s1106003:default": "a93043c40823bd1bc79fb8eea74f4ed92dbf51b693858e9beafb0c008c8a001d",
    "u111701:main_skill_1:s1117002:default": "4e1c1e40c5a683898513d7cc759b925d8f4b2bfae4bc1a108def247cba59d075",
    "u112001:main_skill_1:s1120002:default": "e5fa7195f7ebca8d9b19589f4bdc32cfeb765f1fa8ceaee0cf35a8c6301471c0",
    "u112001:main_skill_evolution_1:s1120012:default": "6f1d708e9a82f0e120781349cb14976f59416b69cfedcaad1da100fd24bd63bf",
    "u112101:main_skill_1:s1121002:default": "fb0f0cfd9267962de25f86b5ba78e753f901a994661d8d0be288f551462a1d7b",
    "u113701:union_burst:s1137001:default": "5b73c3e23886a9912fb87a3d32b9129167a12013fba7809ab7fbef82d4f970e7",
    "u113701:main_skill_1:s1137002:default": "a89f339728b61ce45d0b3adbf82e8c3334b5635d58ed71b344efa6e72baa7930",
    "u113701:main_skill_2:s1137003:default": "9b150a48b4b08e4977b92c581100f074e7feef7a7c0a4621d52ebae56f7b3811",
    "u113701:main_skill_evolution_2:s1137013:default": "9dbc51b813fa2402df28ce0b61df0064bee0d824fd93e3430c6495592d87e025",
    "u114301:union_burst:s1143001:default": "0d8b62ad518ae45f1d3d7cf26970be9dbc7ad26a90ab18d73a81c2178f379512",
    "u114301:main_skill_1:s1143002:default": "ef1608eb3fa719fd59bb326915442fdcbc1c1aeb5127fb44ff95a0cae7eb935f",
    "u141001:union_burst:s1410001:default": "1af982091cf29771d2d70fc99030cc70ea956957e3461fca5a6873f864584854",
    "u141001:main_skill_1:s1410002:default": "9dd9045ca77dfcc48b994d5a5b3432ef563ab59edcf564526fba276a5ddc9901",
    "u141001:main_skill_2:s1410003:default": "cdaa47c02ac01fd81fc7e2662177cb46adc1e1d1936a6bd42d12b61a5b6d4359",
    "u141101:union_burst:s1411001:default": "61ac75de1e2d0e1ec4a4a8e3c2b39a521cdc5e58a8527934a94d5ffce59ec879",
    "u141101:main_skill_1:s1411002:default": "0cbdf2e056303e2c00a8571af34b8647564a3d02cc27a171582adc17ef17df5c",
    "u141101:main_skill_2:s1411003:default": "074e639ba157a244cb955e04a7565242d01c17f871a452ede6a686c0dae3d09c",
    "u141301:union_burst:s1413001:default": "acfb7acf6acb66b0d03b2e47160d2227f49bddf192776d37d77a34569ce4a729",
    "u141301:main_skill_1:s1413002:default": "c800f1d6fea11c5252f05c8a2b282956836b66b947aba16d13e35f0061cf039e",
    "u141301:main_skill_2:s1413003:default": "02c1a8240e8c4ab355776ee9d7d6617346fc729b5b151b578d0c0250dda89961",
    "u141901:union_burst:s1419001:default": "81f7049d88a8b5c791f895c3f8c26cddd323d8dc5eba952b02bd82f51c955be8",
    "u141901:main_skill_1:s1419002:default": "16bc3e26dfe16dc5a7eaaf3b82c6ed7189f32b3f9993084fb0fb1e8188646847",
    "u141901:main_skill_2:s1419003:default": "56be414bef876ddeb4853d39f0098d5347d9a5cdbc87784a62edbc6ae0b2bdfc",
    "u180601:union_burst:s1806001:default": "586dad2b800e497f687d43eefb1e91581e5c5b4f62d3c33cec268dba04acaf85",
}

# Visible slot, action ID, action type, English clause.
CLAUSES = {
    1137001: (
        (1, 113700101, 1, "Deal @ magic damage to one enemy"),
    ),
    1137003: (
        (1, 113700301, 1, "Deal @ magic damage to one enemy"),
    ),
    1137002: (
        (1, 113700201, 10, "Raise own M.ATK by @ for {duration}"),
        (2, 113700202, 10, "Raise own M.CRIT by @ for {duration}"),
        (3, 113700203, 10, "Raise own magic critical damage by 24% for {duration}"),
    ),
    1137013: (
        (1, 113701301, 10, "Raise own M.ATK by @ for {duration}"),
        (2, 113701302, 1, "Deal @ magic damage to one enemy"),
        (3, 113701303, 1, "Deal @ magic damage to one enemy"),
        (4, 113701304, 1, "Deal @ magic damage to one enemy"),
    ),
    1410001: (
        (1, 141000101, 28, "At least 30 seconds left|"),
        (2, 141000102, 1, "Deal @ physical damage to one enemy"),
        (3, 141000103, 10, "Lower its P.DEF by @ for {duration}"),
        (5, 141000105, 28, "Under 30 seconds left|"),
        (6, 141000106, 1, "Deal @ physical damage to all enemies"),
        (7, 141000107, 10, "Lower all enemies' P.DEF by @ for {duration}"),
        (12, 141000112, 35, "Under 10 seconds left|Spend half your Stamina"),
    ),
    1410002: (
        (2, 141000202, 35, "Recover Stamina"),
        (3, 141000203, 28, "At least 30 seconds left|"),
        (4, 141000204, 1, "Deal @ physical damage to one enemy"),
        (5, 141000205, 10, "Lower its P.DEF by @ for {duration}"),
        (6, 141000206, 10, "Increase its critical damage taken by @% for {duration}"),
        (7, 141000207, 7, "Under 30 seconds left|"),
        (8, 141000208, 1, "Deal @ physical damage to enemies within range {range}"),
        (9, 141000209, 10, "Lower P.DEF of enemies within range {range} by @ for {duration}"),
        (10, 141000210, 10, "Increase critical damage taken by enemies within range {range} by @% for {duration}"),
        (12, 141000212, 16, "Under 10 seconds left|Recover @ TP"),
    ),
    1410003: (
        (1, 141000301, 35, "Recover 99 Stamina"),
        (2, 141000302, 10, "Raise own P.DEF and M.DEF by @ for {duration}"),
        (4, 141000304, 83, "Increase own action speed by 100% for {duration}"),
        (7, 141000307, 35, "Under 30 seconds left|Fully restore Stamina"),
    ),
    1411001: (
        (1, 141100101, 1, "Deal @ physical damage three times to one enemy"),
        (2, 141100102, 10, "Reduce its P.DEF by @ for {duration}"),
        (3, 141100103, 10, "Increase its critical damage taken by @% for {duration}"),
        (4, 141100104, 28, "If an ally has higher P.ATK than self|"),
        (5, 141100105, 10, "Raise own physical damage by @% for {duration}"),
        (6, 141100106, 16, "Restore a fixed @ TP to self"),
    ),
    1411002: (
        (1, 141100201, 1, "Deal @ physical damage to one enemy"),
        (3, 141100203, 36, "Create a field of radius {radius} dealing @ physical damage each second for {duration}"),
        (4, 141100204, 38, "Lower M.ATK of enemies inside by @ for {duration}"),
        (5, 141100205, 38, "Lower P.DEF of enemies inside by @ for {duration}"),
        (6, 141100206, 28, "At 9 or more Stamina|"),
        (7, 141100207, 35, "Spend 9 Stamina"),
        (8, 141100208, 16, "Restore @ TP to self"),
        (9, 141100209, 28, "If an ally has higher P.ATK than self|"),
        (11, 141100211, 35, "Spend up to 3 Stamina"),
        (12, 141100212, 16, "Recover up to 60 TP"),
    ),
    1411003: (
        (1, 141100301, 35, "Recover 99 Stamina"),
        (2, 141100302, 10, "Raise own P.DEF and M.DEF by @ for {duration}"),
        (4, 141100304, 83, "Increase own action speed by 100% for {duration}"),
        (6, 141100306, 77, "Gain 2 Stamina whenever an ally uses a UB"),
    ),
    1413001: (
        (1, 141300101, 1, "Deal @ physical damage twice to enemies in range"),
        (3, 141300103, 10, "Lower P.DEF of enemies in range by @ for {duration}"),
        (4, 141300104, 10, "Increase critical damage taken by enemies in range by @% for {duration}"),
        (5, 141300105, 1, "Deal @ physical damage to one enemy"),
    ),
    1413002: (
        (1, 141300201, 1, "Deal @ physical damage to enemies in range"),
        (2, 141300202, 10, "Lower P.DEF of enemies in range by @ for {duration}"),
        (3, 141300203, 10, "Raise own P.ATK by @ for {duration}"),
        (4, 141300204, 16, "Restore @ TP to self"),
        (5, 141300205, 35, "Spend up to 9 Stamina"),
    ),
    1413003: (
        (1, 141300301, 28, "With P.ATK Up|"),
        (2, 141300302, 10, "Raise own P.ATK by @ for {duration}"),
        (3, 141300303, 35, "Recover 3 Stamina"),
        (4, 141300304, 28, "With M.ATK Up|"),
        (5, 141300305, 10, "Raise own P.ATK by @ for {duration}"),
        (6, 141300306, 35, "Recover 3 Stamina"),
        (7, 141300307, 28, "With both attack buffs|"),
        (9, 141300309, 35, "Recover 9 Stamina"),
        (12, 141300312, 4, "Heal all allies for @ HP"),
        (13, 141300313, 28, "Upon first activation|"),
        (15, 141300315, 35, "Recover 99 Stamina"),
        (16, 141300316, 10, "Raise own P.DEF and M.DEF by @ for {duration}"),
        (18, 141300318, 83, "Increase own action speed by 100% for {duration}"),
    ),
    1419001: (
        (1, 141900101, 1, "Deal @ magic damage to enemies in range"),
        (2, 141900102, 10, "Reduce M.DEF of enemies in range by @ for {duration}"),
        (3, 141900103, 10, "Reduce P.ATK and M.ATK of enemies in range by @ for {duration}"),
        (5, 141900105, 21, "Become temporarily invincible"),
        (6, 141900106, 48, "Recover @ HP per second"),
    ),
    1419002: (
        (1, 141900201, 35, "Consume all Kababan-kun Santa Mode stacks"),
        (3, 141900203, 10, "Raise other allies' M.ATK by @ four times for {duration}"),
        (4, 141900204, 10, "Raise other allies' M.CRIT by @ four times for {duration}"),
        (5, 141900205, 10, "Raise other allies' magic critical damage by @% four times for {duration}"),
        (16, 141900216, 45, "Up to four times per battle|"),
        (17, 141900217, 4, "Restore @ HP to other Wind allies"),
        (18, 141900218, 16, "Restore @ TP to other Wind allies"),
    ),
    1419003: (
        (2, 141900302, 1, "Deal @ magic damage to enemies in range"),
        (3, 141900303, 10, "Reduce M.DEF of enemies in range by @ for {duration}"),
        (4, 141900304, 4, "Heal self for @ HP"),
        (5, 141900305, 16, "Restore @ TP to self"),
        (10, 141900310, 77, "Upon first activation|Gain Kababan-kun Santa Mode whenever a stat buff is received"),
    ),
}

EXPECTED = {
    1137001: (
        "►Deal {s1_0} magic damage to one enemy."
    ),
    1137003: (
        "►Deal {s1_0} magic damage to one enemy."
    ),
    1137002: (
        "Cast time: 0.59s.\n"
        "►Raise own M.ATK by {s1_0} for 6s.\n"
        "►Raise own M.CRIT by {s2_0} for 6s.\n"
        "►Raise own magic critical damage by 24% for 6s."
    ),
    1137013: (
        "Cast time: 0.59s.\n"
        "►Raise own M.ATK by {s1_0} for 6s.\n"
        "►Deal {s2_0} magic damage to one enemy.\n"
        "►Deal {s3_0} magic damage to one enemy.\n"
        "►Deal {s4_0} magic damage to one enemy."
    ),
    1410001: (
        "At least 30 seconds left:\n"
        "►Deal {s2_0} physical damage to one enemy.\n"
        "►Lower its P.DEF by {s3_0} for 18s.\n"
        "\n"
        "Under 30 seconds left:\n"
        "►Deal {s6_0} physical damage to all enemies.\n"
        "►Lower all enemies' P.DEF by {s7_0} for 18s.\n"
        "\n"
        "Under 10 seconds left:\n"
        "►Spend half your Stamina."
    ),
    1410002: (
        "Cast time: 1.05s.\n"
        "►Recover Stamina.\n"
        "\n"
        "At least 30 seconds left:\n"
        "►Deal {s4_0} physical damage to one enemy.\n"
        "►Lower its P.DEF by {s5_0} for 12s.\n"
        "►Increase its critical damage taken by {s6_0}% for 12s.\n"
        "\n"
        "Under 30 seconds left:\n"
        "►Deal {s8_0} physical damage to enemies within range 300.\n"
        "►Lower P.DEF of enemies within range 300 by {s9_0} for 12s.\n"
        "►Increase critical damage taken by enemies within range 300 by {s10_0}% for 12s.\n"
        "\n"
        "Under 10 seconds left:\n"
        "►Recover {s12_0} TP."
    ),
    1410003: (
        "Cast time: 1.05s.\n"
        "►Recover 99 Stamina.\n"
        "►Raise own P.DEF and M.DEF by {s2_0} for 180s.\n"
        "►Increase own action speed by 100% for 180s.\n"
        "\n"
        "Under 30 seconds left:\n"
        "►Fully restore Stamina."
    ),
    1411001: (
        "►Deal {s1_0} physical damage three times to one enemy.\n"
        "►Reduce its P.DEF by {s2_0} for 18s.\n"
        "►Increase its critical damage taken by {s3_0}% for 18s.\n"
        "\n"
        "If an ally has higher P.ATK than self:\n"
        "►Raise own physical damage by {s5_0}% for 180s.\n"
        "►Restore a fixed {s6_0} TP to self."
    ),
    1411002: (
        "Cast time: 1.05s.\n"
        "►Deal {s1_0} physical damage to one enemy.\n"
        "►Create a field of radius 300 dealing {s3_0} physical damage each second for 12.5s.\n"
        "►Lower M.ATK of enemies inside by {s4_0} for 12.5s.\n"
        "►Lower P.DEF of enemies inside by {s5_0} for 12.5s.\n"
        "\n"
        "At 9 or more Stamina:\n"
        "►Spend 9 Stamina.\n"
        "►Restore {s8_0} TP to self.\n"
        "\n"
        "If an ally has higher P.ATK than self:\n"
        "►Spend up to 3 Stamina.\n"
        "►Recover up to 60 TP."
    ),
    1411003: (
        "Cast time: 1.05s.\n"
        "►Recover 99 Stamina.\n"
        "►Raise own P.DEF and M.DEF by {s2_0} for 180s.\n"
        "►Increase own action speed by 100% for 180s.\n"
        "►Gain 2 Stamina whenever an ally uses a UB."
    ),
    1413001: (
        "►Deal {s1_0} physical damage twice to enemies in range.\n"
        "►Lower P.DEF of enemies in range by {s3_0} for 18s.\n"
        "►Increase critical damage taken by enemies in range by {s4_0}% for 18s.\n"
        "►Deal {s5_0} physical damage to one enemy."
    ),
    1413002: (
        "Cast time: 1.05s.\n"
        "►Deal {s1_0} physical damage to enemies in range.\n"
        "►Lower P.DEF of enemies in range by {s2_0} for 12s.\n"
        "►Raise own P.ATK by {s3_0} for 12s.\n"
        "►Restore {s4_0} TP to self.\n"
        "►Spend up to 9 Stamina."
    ),
    1413003: (
        "Cast time: 1.05s.\n"
        "With P.ATK Up:\n"
        "►Raise own P.ATK by {s2_0} for 180s.\n"
        "►Recover 3 Stamina.\n"
        "\n"
        "With M.ATK Up:\n"
        "►Raise own P.ATK by {s5_0} for 180s.\n"
        "►Recover 3 Stamina.\n"
        "\n"
        "With both attack buffs:\n"
        "►Recover 9 Stamina.\n"
        "►Heal all allies for {s12_0} HP.\n"
        "\n"
        "Upon first activation:\n"
        "►Recover 99 Stamina.\n"
        "►Raise own P.DEF and M.DEF by {s16_0} for 180s.\n"
        "►Increase own action speed by 100% for 180s."
    ),
    1419001: (
        "►Deal {s1_0} magic damage to enemies in range.\n"
        "►Reduce M.DEF of enemies in range by {s2_0} for 18s.\n"
        "►Reduce P.ATK and M.ATK of enemies in range by {s3_0} for 18s.\n"
        "►Become temporarily invincible.\n"
        "►Recover {s6_0} HP per second."
    ),
    1419002: (
        "Cast time: 1.05s.\n"
        "►Consume all Kababan-kun Santa Mode stacks.\n"
        "►Raise other allies' M.ATK by {s3_0} four times for 18s.\n"
        "►Raise other allies' M.CRIT by {s4_0} four times for 18s.\n"
        "►Raise other allies' magic critical damage by {s5_0}% four times for 18s.\n"
        "\n"
        "Up to four times per battle:\n"
        "►Restore {s17_0} HP to other Wind allies.\n"
        "►Restore {s18_0} TP to other Wind allies."
    ),
    1419003: (
        "Cast time: 1.05s.\n"
        "►Deal {s2_0} magic damage to enemies in range.\n"
        "►Reduce M.DEF of enemies in range by {s3_0} for 12s.\n"
        "►Heal self for {s4_0} HP.\n"
        "►Restore {s5_0} TP to self.\n"
        "\n"
        "Upon first activation:\n"
        "►Gain Kababan-kun Santa Mode whenever a stat buff is received."
    ),
}

SAMPLES = (("101", "202", "303", "404", "505", "606", "707"),
           ("１，２３４", "+25.5", "-36", "4,567", "８９", "62", "73"))
