# Organization Management Guide

This guide covers the multi-organization features in BenGER, allowing institutions and research groups to collaborate while maintaining proper access controls.

## Overview

BenGER supports **multi-organization management** to enable:
- **Collaborative research** across institutions
- **Access control** for tasks and data
- **Institutional oversight** via TUM integration
- **Flexible user permissions** based on organization membership

## User Roles and Organizations

### **Global Roles**
- **Superadmin**: Full system access, can manage all organizations
- **Org Admin**: Can manage their assigned organizations
- **Contributor**: Contributes to their organizations' projects: reads them in full (reference solutions included), annotates and grades; does not create organization projects or change their settings
- **Annotator**: Can annotate tasks from their organizations
- **User**: Basic read access to their organization's tasks

### **Organization Permissions**
Users can belong to multiple organizations, with different roles in each:
- **Organization Admin**: Manage users and tasks within the organization
- **Organization Contributor**: Read, annotate and grade the organization's projects; their admins create and set them up
- **Organization User**: Basic access to organization tasks

## Organization Features

### **Automatic Task Assignment**
When creating a new task:
- **Default organizations**: Creator's organization + TUM (always included)
- **Additional organizations**: Superadmins and TUM users can assign to other organizations
- **Visibility**: Only users from assigned organizations can see the task

### **Organization Display**
Tasks show their associated organizations:
- **Task lists**: Organization badges indicate task membership
- **Task details**: Full organization listing with edit capabilities
- **Visual indicators**: TUM organization specially marked for recognition

## Inviting Users to Organizations

### **Enhanced Invitation Flow** ✨

BenGER provides a streamlined invitation system that allows organization admins to invite new users who will automatically join the organization upon account creation.

#### **How It Works**

1. **Admin sends invitation** with email and role specification
2. **User receives invitation email** with registration link
3. **User creates account** using invitation token
4. **Email verification automatically grants organization access**
5. **User immediately has full organization permissions**

#### **Creating Invitations**

**For Organization Admins:**

1. Navigate to **User Management → Organization Roles**
2. Select your organization from the dropdown
3. Click **Invite** button in the Members section
4. Fill in invitation details:
   - **Email Address**: User's email (must match exactly during signup)
   - **Role**: Select appropriate role (Annotator, Contributor, Org Admin)
5. Click **Send Invitation**

**Invitation Features:**
- ✅ **Automatic email sending** with German/English localization
- ✅ **7-day expiration** for security
- ✅ **Single-use tokens** prevent abuse
- ✅ **Email verification required** before access granted

#### **User Experience for Invited Users**

**Step 1: Receive Invitation**
- Email contains invitation details and signup link
- Link includes secure token for seamless registration

**Step 2: Create Account**
- Click invitation link or enter invitation code manually
- Fill out registration form with **same email address**
- Password and username can be chosen freely

**Step 3: Verify Email**
- Check email for verification message
- Click verification link
- **Automatic organization membership granted immediately**

**Step 4: Access Organization**
- Log in with new credentials
- Full organization access with assigned role
- No additional approval needed

#### **Managing Invitations**

**Tracking Invitations:**
- View pending invitations in organization management interface
- Monitor acceptance status and expiration dates
- See which users have successfully joined

**Invitation States:**
- **Pending**: Invitation sent, awaiting user registration
- **Linked**: User registered, awaiting email verification  
- **Accepted**: User verified email and joined organization
- **Expired**: Invitation past 7-day expiration (can be resent)

#### **Multi-Language Support**

The invitation system provides full German localization:
- **German UI**: "Mit Einladung registrieren", "Einladungscode"
- **German Emails**: Verification emails in German for German users
- **Automatic Detection**: Language detected from browser settings
- **Fallback Support**: English default for unsupported languages

#### **Troubleshooting Invitations**

**Common Issues:**

| Issue | Cause | Solution |
|-------|-------|----------|
| "Invitation not found" | Invalid/expired token | Create new invitation |
| "Email must match" | Different email used | Use exact invitation email |
| "Already accepted" | Token previously used | User already has access |
| German text not showing | Browser language settings | Check Accept-Language header |

**For Admins:**
- **Resend Invitations**: Create new invitation if original expired
- **Check Email Delivery**: Verify invitation emails aren't in spam
- **Monitor Acceptance**: Track invitation success in admin interface

### **Invite links and QR codes**

An invite link lets people join an organization or one of its groups on their own, without a personal email, until a date the admin chooses or, without an expiry date, until it is revoked or used up. Organization admins create links for the organization (card "Einladungslinks und QR-Codes" on the organization page) and for any group; a group's admins create links for their own group (in the group's members view).

**Creating a link:** choose the role it grants (default Annotator; a group link grants a group role, and newcomers join the organization as Annotator), the date until which it is valid (from tomorrow on, with no upper limit) or "Kein Ablaufdatum" for a link without an expiry date (the list and the link page then say "ohne Ablaufdatum"), optionally a maximum number of joins and a name. The role is never higher than what the creator may grant, the same rule as for email invitations.

**Expiry dates in the API:** the same rule applies to invite links (`POST /api/invite-links`) and project share links (`POST /api/projects/{project_id}/shares`). On creation, `expires_at` null or omitted means no expiry date: the link stays valid until it is revoked or used up. A date that is not in the future is refused with 400 `{"code": "expiry_in_past"}`, and on creation a date less than a day ahead with 400 `{"code": "expiry_too_soon", "min_days": 1}`. Changing the date of an existing share link (`PUT /api/projects/{project_id}/shares/{share_id}`) only refuses a date in the past (`expiry_in_past`), so it may be moved to later the same day. An invite link's role, expiry date and cap cannot be changed after creation; only its short name can.

**Sharing:** copy the link, or show its QR code and download it as PNG (for slides and print) or SVG. The link and the code open `/join/<token>` (or `/join/<short name>`, see below), which shows what the link joins.

**Short name:** a link may also get a short name ("Kurzname"), for example `probeklausur`, so people can type `/join/probeklausur` from a flyer or a slide instead of the long token. It is optional, set when creating the link or later with "Kurzname festlegen" on an active link (by whoever may revoke the link), and can be changed or removed at any time. Once a link has a short name, copying the link and its QR code use the short address; the token address keeps working. A short name has 3 to 40 characters: lowercase letters, digits and single hyphens between them (capitals typed into the address are read as lowercase). Words of the platform such as `admin`, `join` or `login` are reserved. Only one active link holds a short name at a time; when that link expires, is used up or is revoked, the short name stops working and another link can take it. The short address opens exactly the same link as the token: same role, expiry date, cap and revocation, and the page shows nothing more than with the token. In the API, `POST /api/invite-links` takes an optional `alias`, `PATCH /api/invite-links/{link_id}` with `{"alias": "..."}` (or `null`) sets or removes it, and the public endpoints and the sign-up take the short name wherever they take the token. Refusals: 400 `{"code": "invite_link_alias_invalid"}` or `{"code": "invite_link_alias_reserved"}`, 409 `{"code": "invite_link_alias_taken"}`, and 409 `{"code": "invite_link_ended"}` for a link that has ended.

**Joining:**
- Signed in: one click on "Beitreten". Existing memberships in other organizations and groups stay unchanged; someone who already belongs to the organization or group keeps their role (a link never lowers or raises it) and only gains what is missing.
- No account yet: "Konto erstellen und beitreten" leads to the normal registration with the terms and email confirmation. The membership is granted when the email address is confirmed; the "check your inbox" and confirmation pages name the organization being joined.
- An account already exists for the address: registration refuses a second account on its first page and offers "Anmelden und beitreten", which signs in and returns to the link.
- A membership an admin ended is not restored by a link; that takes a personal invitation.

**Tracking and revoking:** the list shows each link's status, its uses ("3 von 50 Beitritten") and how many sign-ups still wait for their email confirmation. Revoking stops all further joins at once, including sign-ups that have not confirmed their address yet. Expired, revoked and used-up links move to "Beendete Links". A link whose creator may no longer invite (or whose group was deactivated) shows as invalid: nobody can join through it.

**Security:** links carry a random 256-bit token that is stored only as a hash (plus an encrypted copy so admins can show it again). Expiry, revocation, the join limit and the creator's rights are checked on the server at every join. Opening and redeeming links is rate limited per client address and per link, joining also per account. Every join is recorded with the person and the link. People who open an expired, revoked or used-up link see a German explanation; nothing about the organization is shown for an unusable link.

## Managing Organizations

### **For Superadmins**

#### Creating Organizations
1. Navigate to **Organizations** page
2. Click **Create Organization**
3. Fill in organization details:
   - Name (e.g., "Technical University of Munich")
   - Slug (e.g., "tum")
   - Description
4. Click **Create**

#### Managing Organization Members
1. Go to **Organizations** page
2. Select an organization
3. Click **Manage Users**
4. Add/remove users and assign roles:
   - Search for users by email
   - Set organization-specific roles
   - Update global user roles if needed

#### Editing Organizations
1. Navigate to **Organizations** page
2. Click on organization name
3. Modify name, description, or settings
4. Save changes

### **For TUM Users**

TUM users have special privileges for institutional oversight:
- Can assign any task to additional organizations
- Can modify organization assignments on existing tasks
- Automatic inclusion in all new tasks for oversight

### **For Organization Admins**

Organization admins can:
- Manage users within their organization
- Assign organization-specific roles
- View all tasks associated with their organization
- Invite new users to their organization

## Task Organization Management

### **Task Visibility System**

BenGER implements a comprehensive visibility system to control task access:

#### **Visibility Levels**
- **Public Tasks**: Accessible to all authenticated users, regardless of organization membership
- **Private Tasks**: Only accessible to users who belong to organizations assigned to the task

#### **Access Rules**
1. **Public Tasks**: 
   - Visible in task listings for all users
   - Accessible for viewing, annotation, and evaluation by all users
   - Useful for open research collaborations and public datasets

2. **Private Tasks**:
   - Only visible to users in assigned organizations
   - Default setting for new tasks to ensure data privacy
   - Recommended for sensitive or proprietary research data

3. **Superadmin Override**:
   - Superadmins can access all tasks regardless of visibility or organization
   - Ensures platform administration and oversight capabilities

#### **Default Settings**
- **New Tasks**: Created as private with TUM organization automatically assigned
- **Synced Tasks**: Tasks synced from enterprise systems are private and assigned to TUM
- **Organization Assignment**: Creator's organizations + TUM (for oversight)

### **Creating Tasks with Organizations**
1. Navigate to **Tasks → Create**
2. Fill in task details
3. **Visibility Setting**:
   - Choose "Private" (default, recommended) or "Public"
   - Private tasks are only visible to organization members
   - Public tasks are visible to all platform users
4. **Organization Selection** (for superadmins/TUM users):
   - Default organizations are pre-selected (creator's orgs + TUM)
   - Check additional organizations as needed
   - TUM is always included for institutional oversight
5. Create the task

### **Modifying Task Organizations**
1. Open a task details page
2. In the **Organizations** section, click **Edit** (if permitted)
3. Select/deselect organizations
4. **Visibility**: Change between public/private as needed
5. Click **Save**

**Permission Requirements:**
- Superadmins: Can modify any task's organizations and visibility
- TUM users: Can modify any task's organizations and visibility
- Task creators: Can modify organizations and visibility if they're superadmin or TUM user

## Access Control and Visibility

### **Task Visibility Rules**
Users can see tasks based on the following rules:

**Public Tasks:**
- Visible to all authenticated users
- No organization membership required
- Accessible for viewing, annotation, and evaluation

**Private Tasks:**
- Only visible to users who belong to at least one organization assigned to the task
- Require appropriate role permissions (contributor+ for task management)
- Hidden from users not in assigned organizations

**Superadmin Access:**
- Can see and manage all tasks regardless of visibility or organization
- Full administrative access for platform oversight

### **Navigation Filtering**
The navigation menu adapts based on user permissions:
- **Data management**: Available to superadmin, org_admin, contributor
- **Tasks**: Available to superadmin, contributor
- **Organizations**: Available to superadmin, TUM users
- **Evaluation**: Available based on task access

### **Organization Switching**
Users can work with different organizations:
1. Visit **Organizations** page
2. Use organization switcher to change context
3. See tasks and data relevant to selected organization

## Best Practices

### **For Administrators**
1. **Clear naming**: Use descriptive organization names and slugs
2. **Regular audits**: Review organization memberships periodically
3. **TUM oversight**: Ensure TUM remains involved for institutional compliance
4. **Permission hierarchy**: Use appropriate roles for access control

### **For Task Creators**
1. **Default settings**: Most tasks should use default organization assignment
2. **Collaboration**: Add partner organizations when collaboration is needed
3. **Documentation**: Document organization assignments in task descriptions

### **For Organization Managers**
1. **User management**: Regularly review and update user roles
2. **Access control**: Ensure users have appropriate permissions
3. **Communication**: Coordinate with other organizations on shared tasks

## Troubleshooting

### **Common Issues**

**"I can't see a task I should have access to"**
- Check your organization memberships
- Verify the task is assigned to your organization
- Contact organization admin to verify your roles

**"I can't edit task organizations"**
- Organization editing requires superadmin or TUM user privileges
- Contact a superadmin if organization assignment needs changes

**"Organization switcher not appearing"**
- Organization switcher appears on the Organizations page
- Not all users need organization switching (based on role)

**"Navigation menu items missing"**
- Menu items are filtered based on user permissions
- Contact organization admin to verify your role assignments

### **Getting Help**
- **Organization issues**: Contact your organization admin
- **Permission problems**: Contact a superadmin
- **Technical issues**: Report via GitHub issues
- **Access requests**: Contact system administrators

## API Integration

For developers integrating with BenGER's organization system:

### **Key Endpoints**
- `GET /api/v1/organizations/` - List organizations
- `POST /api/v1/organizations/` - Create organization
- `PUT /api/v1/organizations/{id}` - Update organization
- `GET /api/v1/organizations/{id}/members` - Get organization members
- `POST /api/v1/organizations/{id}/members` - Add organization member

### **Task Organization Fields**
- `organization_ids`: Array of organization IDs
- `organizations`: Full organization objects (in responses)

Tasks automatically include organization information in API responses for proper access control.