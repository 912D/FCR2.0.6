-- medical pack：门诊分诊。只描述患者表；系统表由迁移统一建。
CREATE TABLE IF NOT EXISTS patients (
    id                         INTEGER PRIMARY KEY,
    fever                      REAL,
    cough                      INTEGER,
    runny_nose                 INTEGER,
    sore_throat                INTEGER,
    fatigue                    INTEGER,
    headache                   INTEGER,
    muscle_ache                INTEGER,
    nausea                     INTEGER,
    vomiting                   INTEGER,
    diarrhea                   INTEGER,
    abdominal_pain             INTEGER,
    right_lower_abdominal_pain INTEGER,
    chest_pain                 INTEGER,
    difficulty_breathing       INTEGER,
    loss_of_smell_taste        INTEGER,
    photophobia                INTEGER,
    age                        INTEGER,
    symptoms_provided          INTEGER
);
