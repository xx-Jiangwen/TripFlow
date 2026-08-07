CREATE TABLE IF NOT EXISTS users (
    user_id      VARCHAR(64) PRIMARY KEY,
    nickname     VARCHAR(64),
    created_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at   DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id             VARCHAR(64) PRIMARY KEY,
    dietary_restrictions JSON  NOT NULL,
    travel_style        VARCHAR(32),
    budget_pref_cny     INT,
    interests           JSON,
    travel_companions   JSON,
    version             INT NOT NULL DEFAULT 0,
    created_at          DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at          DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS travel_history (
    history_id     VARCHAR(64) PRIMARY KEY,
    user_id        VARCHAR(64) NOT NULL,
    destination    VARCHAR(64),
    start_date     DATE,
    days           INT,
    itinerary_id   VARCHAR(64),
    notes          TEXT,
    created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_user (user_id)
);