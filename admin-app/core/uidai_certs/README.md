UIDAI public key certificates, downloaded 2026-12-08 from https://uidai.gov.in/en/data-and-download
("UIDAI Certificates Details": Secure QR Code, and Paperless Offline e-KYC). Used by core/idcheck.py to check the
digital signature of an Aadhaar Secure QR code. Expired certificates are kept on purpose: an Aadhaar letter printed
years ago carries a QR signed with the key of that time, and the signature stays valid for the data it signed.
When UIDAI publishes a new certificate, add the .cer file here.
