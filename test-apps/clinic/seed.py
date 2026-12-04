"""Generate fake clinic test data (standard library only).

Writes seed_data.sql in the same folder. Run it against PostgreSQL or MySQL
after docker-compose starts the databases.
"""

import random
from datetime import date, timedelta

random.seed(42)

# ---------------- Verhoeff algorithm (synthetic Aadhaar numbers) ----------------
MUL = [
    [0,1,2,3,4,5,6,7,8,9],
    [1,2,3,4,0,6,7,8,9,5],
    [2,3,4,0,1,7,8,9,5,6],
    [3,4,0,1,2,8,9,5,6,7],
    [4,0,1,2,3,9,5,6,7,8],
    [5,9,8,7,6,0,4,3,2,1],
    [6,5,9,8,7,1,0,4,3,2],
    [7,6,5,9,8,2,1,0,4,3],
    [8,7,6,5,9,3,2,1,0,4],
    [9,8,7,6,5,4,3,2,1,0],
]

PERM = [
    [0,1,2,3,4,5,6,7,8,9],
    [1,5,7,6,2,8,3,0,9,4],
    [5,8,0,3,7,9,6,1,4,2],
    [8,9,1,6,0,4,3,5,2,7],
    [9,4,5,3,1,2,6,8,7,0],
    [4,2,8,6,5,7,3,9,0,1],
    [2,7,9,3,8,0,6,4,1,5],
    [7,0,4,6,9,1,3,2,5,8],
]

INV = [0,4,3,2,1,5,6,7,8,9]


def verhoeff_valid(num_str):
    c = 0
    for i, ch in enumerate(reversed(num_str)):
        c = MUL[c][PERM[i % 8][int(ch)]]
    return INV[c] == 0


def generate_aadhaar():
    """Return a 12-digit synthetic number that passes Verhoeff check."""
    base = ''.join(str(random.randint(0, 9)) for _ in range(11))
    for d in range(10):
        cand = base + str(d)
        if verhoeff_valid(cand):
            return cand
    return base + '0'


# ---------------- Fake Indian name lists ----------------
FIRST_NAMES = [
    "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Ayaan",
    "Krishna", "Ishaan", "Shaurya", "Atharv", "Dev", "Rudra", "Kabir",
    "Ananya", "Diya", "Pari", "Myra", "Saanvi", "Aadhya", "Inaya", "Kiara",
    "Riya", "Kavya", "Anika", "Ishani", "Meera", "Priya", "Neha", "Pooja",
    "Rahul", "Vikram", "Rohan", "Karan", "Amit", "Suresh", "Rajesh", "Sanjay",
    "Sunita", "Kavita", "Geeta", "Seema", "Rekha", "Anita", "Sangeeta", "Lata"
]
LAST_NAMES = [
    "Sharma", "Verma", "Singh", "Kumar", "Patel", "Reddy", "Nair", "Iyer",
    "Joshi", "Desai", "Kulkarni", "Menon", "Rao", "Gowda", "Yadav", "Gupta",
    "Agarwal", "Jain", "Khanna", "Malhotra", "Chopra", "Bose", "Ghosh", "Das",
    "Mukherjee", "Sanyal", "Tagore", "Banerjee", "Chatterjee", "Sarkar", "Roy"
]


def random_name():
    return random.choice(FIRST_NAMES) + " " + random.choice(LAST_NAMES)


def random_email(name):
    base = name.lower().replace(" ", ".")
    return f"{base}{random.randint(1, 999)}@example.com"


def random_mobile():
    return str(random.randint(6, 9)) + ''.join(str(random.randint(0, 9)) for _ in range(9))


def random_date(start, end):
    return start + timedelta(days=random.randint(0, (end - start).days))


# ---------------- Generate data ----------------
TODAY = date(2026, 11, 25)

patients = []
for i in range(1, 301):
    name = random_name()
    mobile = random_mobile()

    # Consent: 10% missing
    consented = random.random() > 0.10
    consented_at = None
    if consented:
        consented_at = random_date(date(2023, 1, 1), TODAY).isoformat()

    # Erasure: 5% have requests; 60% completed, 40% overdue
    deletion_requested_at = None
    erased_at = None
    if random.random() < 0.05:
        deletion_requested_at = random_date(date(2025, 1, 1), TODAY).isoformat()
        if random.random() < 0.60:
            erased_at = random_date(
                date.fromisoformat(deletion_requested_at), TODAY
            ).isoformat()

    # Inactive: 15% have no activity in 3+ years
    last_activity = None
    if random.random() < 0.15:
        last_activity = random_date(date(2020, 1, 1), date(2023, 12, 31)).isoformat()
    else:
        last_activity = random_date(date(2024, 1, 1), TODAY).isoformat()

    patients.append({
        "id": i,
        "full_name": name,
        "email": random_email(name),
        "mobile": mobile,
        "date_of_birth": random_date(date(1950, 1, 1), date(2010, 12, 31)).isoformat(),
        "gender": random.choice(["M", "F", "O"]),
        "address_line": f"{random.randint(1, 999)} {random.choice(['MG Road', 'Park Street', 'Nehru Road', 'Lakshmi Nagar'])}",
        "city": random.choice(["Mumbai", "Delhi", "Bangalore", "Chennai", "Kolkata", "Hyderabad", "Pune", "Ahmedabad"]),
        "pincode": f"{random.randint(100000, 999999)}",
        "aadhaar_number": generate_aadhaar(),
        "privacy_notice_version": random.choice(["v1.0", "v1.1", "v2.0"]),
        "consented_at": consented_at,
        "sms_reminders_opt_in": random.choice([True, False]),
        "deletion_requested_at": deletion_requested_at,
        "erased_at": erased_at,
        "created_at": random_date(date(2023, 1, 1), TODAY).isoformat(),
        "last_activity": last_activity,
    })

doctors = [
    (1, "Dr. Anita Deshmukh", "Cardiology"),
    (2, "Dr. Ramesh Iyer", "Orthopedics"),
    (3, "Dr. Sunita Rao", "Pediatrics"),
    (4, "Dr. Vikram Mehta", "Dermatology"),
    (5, "Dr. Neha Agarwal", "Gynecology"),
    (6, "Dr. Arjun Nair", "General Medicine"),
    (7, "Dr. Kavita Singh", "Ophthalmology"),
    (8, "Dr. Suresh Patel", "ENT"),
    (9, "Dr. Meera Joshi", "Psychiatry"),
    (10, "Dr. Rajesh Kumar", "Neurology"),
]

appointments = []
for i in range(1, 201):
    pid = random.randint(1, 300)
    did = random.randint(1, 10)
    slot = random_date(date(2024, 1, 1), TODAY)
    reason = random.choice([
        "Follow-up", "Consultation", "Vaccination", "Health checkup",
        "Prescription refill", "Lab review", "Post-surgery check"
    ])
    appointments.append((i, pid, did, slot.isoformat(), reason))

prescriptions = []
for i in range(1, 151):
    aid = random.randint(1, 200)
    medicine = random.choice(["Paracetamol", "Omeprazole", "Amlodipine", "Metformin", "Atorvastatin"])
    dosage = random.choice(["500mg", "10mg", "5mg", "20mg", "1 tablet twice daily"])
    # Some notes contain PII (name or phone)
    patient = patients[aid - 1] if aid <= len(patients) else patients[0]
    if random.random() < 0.30:
        notes = f"Patient {patient['full_name']} - contact {patient['mobile']} if side effects."
    else:
        notes = random.choice([
            "Take after food.", "Do not drive.", "Store in cool place.",
            "Complete full course.", "Report any rash immediately."
        ])
    prescriptions.append((i, aid, medicine, dosage, notes))

lab_results = []
for i in range(1, 101):
    pid = random.randint(1, 300)
    test = random.choice(["Blood Sugar", "Lipid Profile", "CBC", "Thyroid", "Liver Function"])
    result_text = random.choice([
        "Within normal limits.", "Slightly elevated.", "Repeat in 3 months.",
        "Consult doctor.", "Borderline high."
    ])
    # Some contain PII
    patient = patients[pid - 1]
    if random.random() < 0.20:
        result_text += f" Patient: {patient['full_name']}, Phone: {patient['mobile']}."
    lab_results.append((i, pid, test, result_text))

invoices = []
for i in range(1, 81):
    pid = random.randint(1, 300)
    amount = round(random.uniform(200, 5000), 2)
    gstin = f"{random.randint(10,99)}AAAA{random.randint(1000,9999)}Z{random.randint(1,9)}"
    paid_at = random_date(date(2024, 1, 1), TODAY).isoformat() if random.random() < 0.8 else None
    invoices.append((i, pid, amount, gstin, paid_at))

# ---------------- Write SQL ----------------
lines = []
lines.append("-- Clinic seed data (generated by seed.py, fixed seed=42)")
lines.append("-- Fake data only - never real patient information")
lines.append("")

lines.append("-- Doctors")
for d in doctors:
    lines.append(f"INSERT INTO doctors (id, name, speciality) VALUES ({d[0]}, '{d[1]}', '{d[2]}');")

lines.append("")
lines.append("-- Patients")
for p in patients:
    def sql_val(v):
        if v is None:
            return "NULL"
        if isinstance(v, bool):
            return "TRUE" if v else "FALSE"
        return f"'{str(v).replace(chr(39), chr(39)+chr(39))}'"
    cols = [
    str(p["id"]), sql_val(p["full_name"]), sql_val(p["email"]), sql_val(p["mobile"]),
    sql_val(p["date_of_birth"]), sql_val(p["gender"]), sql_val(p["address_line"]),
    sql_val(p["city"]), sql_val(p["pincode"]), sql_val(p["aadhaar_number"]),
    sql_val(p["privacy_notice_version"]), sql_val(p["consented_at"]),
    "TRUE" if p["sms_reminders_opt_in"] else "FALSE",
    sql_val(p["deletion_requested_at"]), sql_val(p["erased_at"]),
    sql_val(p["created_at"]), sql_val(p["last_activity"]),
]
    lines.append(f"INSERT INTO patients (id, full_name, email, mobile, date_of_birth, gender, address_line, city, pincode, aadhaar_number, privacy_notice_version, consented_at, sms_reminders_opt_in, deletion_requested_at, erased_at, created_at,last_activity) VALUES ({', '.join(cols)});")

lines.append("")
lines.append("-- Appointments")
for a in appointments:
    lines.append(f"INSERT INTO appointments (id, patient_id, doctor_id, slot_at, reason, created_at) VALUES ({a[0]}, {a[1]}, {a[2]}, '{a[3]}', '{a[4]}', '{a[3]}');")

lines.append("")
lines.append("-- Prescriptions")
for p in prescriptions:
    notes = p[4].replace("'", "''")
    lines.append(f"INSERT INTO prescriptions (id, appointment_id, medicine, dosage, notes) VALUES ({p[0]}, {p[1]}, '{p[2]}', '{p[3]}', '{notes}');")

lines.append("")
lines.append("-- Lab results")
for l in lab_results:
    text = l[3].replace("'", "''")
    lines.append(f"INSERT INTO lab_results (id, patient_id, test_name, result_text, created_at) VALUES ({l[0]}, {l[1]}, '{l[2]}', '{text}', '{random_date(date(2024, 1, 1), TODAY).isoformat()}');")

lines.append("")
lines.append("-- Invoices")
for inv in invoices:
    paid = f"'{inv[4]}'" if inv[4] else "NULL"
    lines.append(f"INSERT INTO invoices (id, patient_id, amount_inr, gstin, paid_at) VALUES ({inv[0]}, {inv[1]}, {inv[2]}, '{inv[3]}', {paid});")

lines.append("")
lines.append("-- End of seed data")

out_path = __import__("pathlib").Path(__file__).with_name("seed_data.sql")
out_path.write_text("\n".join(lines), encoding="utf-8")
print(f"Wrote {out_path} with {len(patients)} patients, {len(appointments)} appointments, {len(prescriptions)} prescriptions, {len(lab_results)} lab results, {len(invoices)} invoices.")