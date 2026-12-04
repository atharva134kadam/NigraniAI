
-- Clinic test database schema (PostgreSQL). Times are TIMESTAMPTZ (with time zone), as in Supabase projects.

CREATE TABLE doctors (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    speciality VARCHAR(100)
);

CREATE TABLE clinic_staff (
    id SERIAL PRIMARY KEY,
    staff_name VARCHAR(100) NOT NULL,
    role VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE patients (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(100) NOT NULL,
    email VARCHAR(255),
    mobile VARCHAR(20),
    date_of_birth DATE,
    gender VARCHAR(10),
    address_line VARCHAR(255),
    city VARCHAR(100),
    pincode VARCHAR(10),
    aadhaar_number VARCHAR(16),
    privacy_notice_version VARCHAR(20),
    consented_at TIMESTAMPTZ,
    sms_reminders_opt_in BOOLEAN DEFAULT FALSE,
    deletion_requested_at TIMESTAMPTZ,
    erased_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    last_activity DATE
);

CREATE TABLE patient_logins (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    expires_at TIMESTAMPTZ,
    revoked BOOLEAN DEFAULT FALSE
);

CREATE TABLE appointments (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    doctor_id INTEGER NOT NULL REFERENCES doctors(id),
    slot_at TIMESTAMPTZ NOT NULL,
    reason TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE prescriptions (
    id SERIAL PRIMARY KEY,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    medicine VARCHAR(100) NOT NULL,
    dosage VARCHAR(50),
    notes TEXT
);

CREATE TABLE lab_results (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    test_name VARCHAR(100) NOT NULL,
    result_text TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE invoices (
    id SERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    amount_inr DECIMAL(10,2) NOT NULL,
    gstin VARCHAR(15),
    paid_at TIMESTAMPTZ
);
