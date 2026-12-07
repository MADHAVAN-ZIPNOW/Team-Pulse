## APP A: DoseCircle (owner: Monika Balamani)

### Purpose
Help patients take medicines on time and let a family member know when doses are missed. It also records why doses are skipped.

### Features (MVP only)
1. Sign up and login with phone number and OTP.
2. Add a medicine by typing, or by photo of a prescription (on-device text recognition, user confirms every field).
3. Daily dose alarms with a large "Taken" button and a "Skip" button.
4. Skip reason prompt: Forgot, Side effects, Cost, Felt better, Other.
5. Family circle: invite one or more caregivers by phone number; caregiver sees status and gets alerts.
6. Missed-dose alert to caregivers 30 minutes after the scheduled time.
7. Refill reminder when remaining quantity is 5 doses or fewer.
8. Weekly adherence report (PDF export) for the doctor.
9. Languages: English, Tamil, Hindi. Language selector on first launch.

### Business rules
- A dose is TAKEN if marked within 60 minutes after scheduled time, otherwise MISSED.
- Alarm repeats every 10 minutes, up to 3 times, until Taken or Skip is pressed.
- Missed-dose alert is sent once per dose, never more.
- Caregivers see medicine name and status only, not notes or skip reasons, unless the patient turns on "Share reasons".
- Adherence % = taken doses / scheduled doses in the period x 100. Skipped counts as not taken.
- Refill reminder is sent once when quantity first drops to 5 or fewer, and again only after a refill is recorded.
- A medicine cannot have a start date in the past by more than 30 days or an end date before the start date.
- Deleting a medicine keeps past dose logs (soft delete).
- Maximum 20 active medicines per patient, maximum 5 caregivers per patient.
- The app must not give medical advice, dose suggestions or interaction warnings. Show this disclaimer on the Add Medicine screen: "DoseCircle is a reminder tool. It does not give medical advice."

### Database (PostgreSQL)
- users(id uuid pk, phone text unique, name text, language text check in ('en','ta','hi'), role text check in ('patient','caregiver'), created_at timestamptz)
- medicines(id uuid pk, patient_id fk users, name text, strength text, quantity_remaining int, start_date date, end_date date, deleted_at timestamptz null)
- schedules(id uuid pk, medicine_id fk, time_of_day time, days_of_week int[])
- dose_logs(id uuid pk, schedule_id fk, scheduled_at timestamptz, status text check in ('pending','taken','missed','skipped'), acted_at timestamptz null, skip_reason text null)
- circles(id uuid pk, patient_id fk users, caregiver_id fk users, share_reasons boolean default false, status text check in ('invited','active','removed'))
- notifications(id uuid pk, user_id fk, type text, payload jsonb, sent_at timestamptz)
Indexes on dose_logs(scheduled_at, status) and medicines(patient_id).

### API (/api/v1)
- POST /auth/otp/request, POST /auth/otp/verify, POST /auth/refresh
- GET/POST /medicines, PATCH/DELETE /medicines/{id}
- POST /medicines/{id}/schedules
- GET /doses?date=YYYY-MM-DD
- POST /doses/{id}/take, POST /doses/{id}/skip (body: reason)
- POST /circle/invite, POST /circle/accept, DELETE /circle/{id}
- GET /circle/patients (caregiver view)
- GET /reports/adherence?from=&to=&format=pdf|json

### UI
- Colors: primary teal #00796B, accent amber #FFB300, background #F7FAF9, surface #FFFFFF, text #1B1B1B, success #2E7D32, error #D32F2F.
- Fonts: Noto Sans and Noto Sans Tamil. Body text 18 sp minimum, headings 24 sp, buttons 20 sp.
- Screens: Language select, Login/OTP, Today (list of doses), Add Medicine, Medicine Detail, Alarm (full screen), Circle, Report, Settings.
- Alarm screen: medicine name in 32 sp, large green button "Taken" (full width, 72 dp tall), outlined button "Skip".
- Exact texts (English): Today screen title "Today's Medicines"; empty state "No medicines yet. Tap + to add your first one."; Taken button "Taken"; skip title "Why are you skipping?"; missed alert to caregiver "{name} missed {medicine} at {time}."; refill "{medicine} is running low. Only {n} doses left."
- Every text must exist in en, ta, hi files. Flag any missing translation.
